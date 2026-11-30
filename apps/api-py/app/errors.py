import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger(__name__)


class ApiError(Exception):
    """Raised from a route to return {"error": {"code", "message"}} with a status."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def error_body(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


# Friendlier wording for the fields people actually type into.
FIELD_MESSAGES = {
    "email": "Enter a valid email address.",
    "password": "Password must be at least 8 characters",
    "jd": "Job description is required",
    "companyUrl": "A valid company URL is required",
    "days": "Days must be a whole number between 1 and 90",
    "confidence": "confidence must be 1-5.",
}


def _validation_message(exc: RequestValidationError) -> str:
    errors = exc.errors()
    if not errors:
        return "Invalid input"
    first = errors[0]
    loc = [str(p) for p in first.get("loc", []) if p != "body"]
    if first.get("type") in ("json_invalid", "model_attributes_type") or not loc:
        return "Request body must be a JSON object." if not loc else first.get("msg", "Invalid input")
    field = loc[-1] if not loc[-1].isdigit() else loc[-2] if len(loc) > 1 else loc[-1]
    if field in FIELD_MESSAGES:
        return FIELD_MESSAGES[field]
    msg = first.get("msg", "Invalid input")
    if msg.startswith("Value error, "):
        msg = msg[len("Value error, "):]
    return f"{'.'.join(loc)}: {msg}"


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_req: Request, exc: ApiError):
        return JSONResponse(error_body(exc.code, exc.message), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(req: Request, exc: RequestValidationError):
        # Don't tell a caller which part of a login attempt was wrong.
        if req.url.path == "/api/auth/login":
            return JSONResponse(error_body("INVALID_CREDENTIALS", "Invalid email or password."), status_code=400)
        return JSONResponse(error_body("VALIDATION_ERROR", _validation_message(exc)), status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_req: Request, exc: StarletteHTTPException):
        if exc.status_code in (404, 405):
            return JSONResponse(error_body("NOT_FOUND", "Route not found."), status_code=404)
        return JSONResponse(error_body("HTTP_ERROR", str(exc.detail)), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def _unhandled(_req: Request, exc: Exception):
        log.exception("Unhandled error", exc_info=exc)
        return JSONResponse(error_body("INTERNAL_ERROR", "Something went wrong."), status_code=500)
