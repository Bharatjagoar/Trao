import re

from bson import ObjectId
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, field_validator
from pymongo.errors import DuplicateKeyError

from app.auth.deps import current_user_id
from app.auth.security import COOKIE_NAME, cookie_options, hash_password, sign_session, verify_password
from app.db import get_db, utcnow
from app.errors import ApiError
from app.schema.api_models import ErrorResponse, UserResponse

router = APIRouter(prefix="/api/auth", tags=["Auth"])

EMAIL_RE = re.compile(r"^(?!\.)(?!.*\.\.)[A-Z0-9_'+\-.]*[A-Z0-9_+\-]@([A-Z0-9][A-Z0-9\-]*\.)+[A-Z]{2,}$", re.I)


class Credentials(BaseModel):
    email: str
    password: str = Field(min_length=8)

    @field_validator("email")
    @classmethod
    def _valid_email(cls, value: str) -> str:
        value = value.strip().lower()
        if not EMAIL_RE.match(value):
            raise ValueError("Invalid email")
        return value


def _user_out(user: dict) -> dict:
    return {"user": {"id": str(user["_id"]), "email": user["email"]}}


@router.post(
    "/register",
    status_code=201,
    summary="Create an account",
    response_model=UserResponse,
    responses={400: {"model": ErrorResponse}, 409: {"model": ErrorResponse, "description": "Email already registered"}},
)
async def register(body: Credentials, response: Response):
    db = get_db()
    if await db.users.find_one({"email": body.email}):
        raise ApiError(409, "EMAIL_TAKEN", "An account with that email already exists.")

    now = utcnow()
    user = {
        "email": body.email,
        "passwordHash": await hash_password(body.password),
        "createdAt": now,
        "updatedAt": now,
        "__v": 0,
    }
    try:
        result = await db.users.insert_one(user)
    except DuplicateKeyError:
        raise ApiError(409, "EMAIL_TAKEN", "An account with that email already exists.")
    user["_id"] = result.inserted_id

    response.set_cookie(COOKIE_NAME, sign_session(str(user["_id"]), user["email"]), **cookie_options())
    return _user_out(user)


@router.post(
    "/login",
    summary="Log in",
    response_model=UserResponse,
    responses={401: {"model": ErrorResponse, "description": "Invalid credentials"}},
)
async def login(body: Credentials, response: Response):
    user = await get_db().users.find_one({"email": body.email})
    if not user or not await verify_password(body.password, user.get("passwordHash", "")):
        raise ApiError(401, "INVALID_CREDENTIALS", "Invalid email or password.")

    response.set_cookie(COOKIE_NAME, sign_session(str(user["_id"]), user["email"]), **cookie_options())
    return _user_out(user)


@router.post("/logout", status_code=204, summary="Log out", response_class=Response)
async def logout():
    response = Response(status_code=204)
    response.delete_cookie(COOKIE_NAME, path="/")
    return response


@router.get(
    "/me",
    summary="Get the current session's user",
    response_model=UserResponse,
    responses={401: {"model": ErrorResponse, "description": "Not signed in"}},
)
async def me(user_id: ObjectId = Depends(current_user_id)):
    user = await get_db().users.find_one({"_id": user_id})
    if not user:
        raise ApiError(401, "UNAUTHENTICATED", "Sign in required.")
    return _user_out(user)
