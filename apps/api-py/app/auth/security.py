import asyncio
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from app.config import settings

SALT_ROUNDS = 10
SESSION_TTL = timedelta(days=7)
COOKIE_NAME = "session"


def _secret(password: str) -> bytes:
    # bcrypt only looks at the first 72 bytes; truncate explicitly so long
    # passwords behave the same as hashes created by the old Node backend.
    return password.encode()[:72]


async def hash_password(password: str) -> str:
    # bcrypt is deliberately slow; keep it off the event loop.
    hashed = await asyncio.to_thread(bcrypt.hashpw, _secret(password), bcrypt.gensalt(SALT_ROUNDS))
    return hashed.decode()


async def verify_password(password: str, password_hash: str) -> bool:
    try:
        return await asyncio.to_thread(bcrypt.checkpw, _secret(password), password_hash.encode())
    except ValueError:
        return False


def sign_session(user_id: str, email: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": user_id, "email": email, "iat": now, "exp": now + SESSION_TTL}
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def verify_session(token: str) -> dict | None:
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None


def cookie_options() -> dict:
    # Cross-origin deployments need SameSite=None, which browsers only accept
    # together with Secure, so that only kicks in for production.
    return {
        "httponly": True,
        "secure": settings.is_prod,
        "samesite": "none" if settings.is_prod else "lax",
        "max_age": int(SESSION_TTL.total_seconds()),
        "path": "/",
    }
