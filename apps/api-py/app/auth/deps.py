from bson import ObjectId
from fastapi import Depends
from fastapi.security import APIKeyCookie

from app.auth.security import COOKIE_NAME, verify_session
from app.errors import ApiError

session_cookie = APIKeyCookie(name=COOKIE_NAME, auto_error=False, scheme_name="sessionCookie")


async def current_user_id(token: str | None = Depends(session_cookie)) -> ObjectId:
    if not token:
        raise ApiError(401, "UNAUTHENTICATED", "Sign in required.")
    payload = verify_session(token)
    if not payload or not ObjectId.is_valid(payload.get("sub", "")):
        raise ApiError(401, "SESSION_EXPIRED", "Your session has expired. Please sign in again.")
    return ObjectId(payload["sub"])
