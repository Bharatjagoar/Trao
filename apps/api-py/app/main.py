import hmac
import logging
import os
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import JSONResponse

from app.auth.routes import router as auth_router
from app.config import settings
from app.db import connect_db, disconnect_db, get_db, utcnow
from app.errors import error_body, register_error_handlers
from app.mcp_server import build_server
from app.routes.kits import router as kits_router
from app.schema.api_models import Health

MAX_BODY_BYTES = 2 * 1024 * 1024

DESCRIPTION = """Turns a job description + a company URL into a structured, editable interview
preparation kit. Session auth is a signed JWT in an httpOnly cookie: call
`/api/auth/login` first and the cookie is sent automatically on later requests."""

TAGS = [
    {"name": "Auth", "description": "Registration and cookie sessions"},
    {"name": "Kits", "description": "Create, list, read and delete kits"},
    {"name": "Builder", "description": "Inline edits to a generated kit"},
    {"name": "Regenerate", "description": "Regenerate a single section"},
    {"name": "Practice", "description": "Flashcard practice mode"},
    {"name": "Retrieval", "description": "Inspect a kit's RAG index and generation trace"},
]

MCP_PATH = "/api/mcp"


def create_app(*, with_db: bool = True) -> FastAPI:
    # The research tools are also served over MCP (streamable HTTP) when a
    # token is configured; the generation graph connects to this endpoint.
    mcp_token = os.getenv("MCP_TOKEN", "")
    mcp = build_server(allow_private_networks=False) if mcp_token else None

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        async with AsyncExitStack() as stack:
            if mcp is not None:
                await stack.enter_async_context(mcp.session_manager.run())
            if with_db:
                await connect_db()
                stack.push_async_callback(disconnect_db)
                await fail_interrupted_generations()
            yield

    app = FastAPI(
        title="AI Interview Prep Kit API",
        version="2.0.0",
        description=DESCRIPTION,
        openapi_tags=TAGS,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/docs.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.cors_origin],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def limit_body_size(request: Request, call_next):
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_BODY_BYTES:
            return JSONResponse(error_body("PAYLOAD_TOO_LARGE", "Request body is too large."), status_code=413)
        return await call_next(request)

    @app.middleware("http")
    async def require_mcp_token(request: Request, call_next):
        if request.url.path.startswith(MCP_PATH):
            supplied = request.headers.get("authorization", "")
            if mcp is None or not hmac.compare_digest(supplied, f"Bearer {mcp_token}"):
                return JSONResponse(error_body("UNAUTHORIZED", "A valid MCP bearer token is required."), status_code=401)
        return await call_next(request)

    register_error_handlers(app)

    @app.get("/health", tags=["Kits"], summary="Liveness check", response_model=Health)
    @app.get("/api/health", include_in_schema=False)
    async def health():
        return {"ok": True}

    @app.get("/api/docs", include_in_schema=False)
    @app.get("/api/docs/", include_in_schema=False)
    async def swagger_ui():
        return get_swagger_ui_html(openapi_url="/api/docs.json", title="AI Interview Prep Kit API")

    app.include_router(auth_router)
    app.include_router(kits_router)
    if mcp is not None:
        app.mount(MCP_PATH, mcp.streamable_http_app())
    app.openapi = lambda: _openapi(app)
    return app


async def fail_interrupted_generations() -> None:
    """Generation runs as an in-process background task, so a restart kills any
    run in flight. Mark those kits failed instead of leaving them "generating"
    forever; the user can resubmit."""
    result = await get_db().kits.update_many(
        {"status": {"$in": ["pending", "generating"]}},
        {
            "$set": {
                "status": "failed",
                "error": {"code": "GENERATION_INTERRUPTED", "message": "Generation was interrupted by a server restart. Please submit it again."},
                "updatedAt": utcnow(),
            }
        },
    )
    if result.modified_count:
        logging.getLogger(__name__).warning("Marked %d interrupted generation(s) as failed", result.modified_count)


def _openapi(app: FastAPI) -> dict:
    """Validation failures are answered with 400 and the shared error envelope
    (see errors.py), so document that instead of FastAPI's default 422."""
    if app.openapi_schema:
        return app.openapi_schema
    from fastapi.openapi.utils import get_openapi

    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
        tags=app.openapi_tags,
    )
    error_ref = {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}}}
    for operations in schema.get("paths", {}).values():
        for operation in operations.values():
            responses = operation.get("responses", {})
            if responses.pop("422", None) is not None and "400" not in responses:
                responses["400"] = {"description": "Validation error", **error_ref}
    for name in ("HTTPValidationError", "ValidationError"):
        schema.get("components", {}).get("schemas", {}).pop(name, None)
    app.openapi_schema = schema
    return schema


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
app = create_app()


def run() -> None:
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=settings.port, proxy_headers=True)


if __name__ == "__main__":
    run()
