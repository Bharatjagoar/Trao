import logging
from datetime import datetime, timezone

from pymongo import ASCENDING, AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from app.config import settings

log = logging.getLogger(__name__)

_client: AsyncMongoClient | None = None
_db: AsyncDatabase | None = None


async def connect_db(uri: str | None = None) -> AsyncDatabase:
    global _client, _db
    if _db is not None:
        return _db
    _client = AsyncMongoClient(uri or settings.mongodb_uri)
    _db = _client.get_default_database("trao-interview-kit")
    await _client.admin.command("ping")
    await _ensure_indexes(_db)
    return _db


async def disconnect_db() -> None:
    global _client, _db
    if _client is not None:
        await _client.close()
    _client = None
    _db = None


def get_db() -> AsyncDatabase:
    if _db is None:
        raise RuntimeError("Database is not connected")
    return _db


async def _ensure_indexes(db: AsyncDatabase) -> None:
    specs = [
        (db.users, [("email", ASCENDING)], {"unique": True}),
        (db.kits, [("userId", ASCENDING)], {}),
        (db.kits, [("dedupeKey", ASCENDING)], {}),
        (db.kits, [("userId", ASCENDING), ("dedupeKey", ASCENDING)], {}),
    ]
    for collection, keys, options in specs:
        try:
            await collection.create_index(keys, **options)
        except Exception as err:  # an equivalent index with different options already exists
            log.warning("Index %s on %s not created: %s", keys, collection.name, err)


def utcnow() -> datetime:
    # Mongo stores millisecond precision; truncate so values round-trip exactly.
    now = datetime.now(timezone.utc)
    return now.replace(microsecond=(now.microsecond // 1000) * 1000)


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
