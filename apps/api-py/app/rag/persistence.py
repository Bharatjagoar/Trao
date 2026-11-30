"""Stores a kit's vector index in MongoDB (one document per chunk) so
regeneration and search can reuse it without re-crawling or re-embedding."""

from bson import ObjectId

from app.db import get_db
from app.rag.embeddings import get_embeddings
from app.rag.store import KitVectorStore


async def save_index(kit_id: ObjectId, store: KitVectorStore, embedding_model: str) -> int:
    chunks = get_db().kit_chunks
    await chunks.delete_many({"kitId": kit_id})
    records = store.to_records()
    if records:
        await chunks.insert_many([{**r, "kitId": kit_id, "embeddingModel": embedding_model} for r in records])
    return len(records)


async def load_index(kit_id: ObjectId) -> KitVectorStore | None:
    records = await get_db().kit_chunks.find({"kitId": kit_id}, {"_id": 0, "kitId": 0}).to_list()
    if not records:
        return None
    return KitVectorStore.from_records(records, get_embeddings(records[0].get("embeddingModel")))


async def delete_index(kit_id: ObjectId) -> None:
    await get_db().kit_chunks.delete_many({"kitId": kit_id})
