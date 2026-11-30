"""Turns research documents into a searchable index and formats retrieved
passages for prompts."""

import asyncio
import os
from dataclasses import dataclass

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.rag.embeddings import get_embeddings
from app.rag.store import KitVectorStore

CHUNK_SIZE = 900
CHUNK_OVERLAP = 120
# Embedding calls are the rate-limited part (the Gemini free tier meters
# about 100 texts a minute), so the corpus is capped below that to leave room
# for query embeddings. Hiring pages and interview discussion go first.
MAX_CHUNKS = int(os.getenv("RAG_MAX_CHUNKS", "64"))
MAX_CHUNKS_PER_SOURCE = 8
KIND_PRIORITY = {"hiring_page": 0, "discussion": 1, "search_answer": 1, "company_page": 2}

_splitter = RecursiveCharacterTextSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP)


@dataclass
class IndexResult:
    store: KitVectorStore
    embedding_model: str
    sources: int
    chunks: int
    dropped_chunks: int


def chunk_documents(documents: list[dict]) -> tuple[list[Document], int]:
    """Split each document, keep at most MAX_CHUNKS_PER_SOURCE per source, then
    fill the corpus budget in priority order."""
    ordered = sorted(documents, key=lambda d: KIND_PRIORITY.get(d.get("kind", ""), 3))
    chunks: list[Document] = []
    dropped = 0
    for doc in ordered:
        text = (doc.get("text") or "").strip()
        if not text:
            continue
        header = f"{doc.get('title') or doc['source']}\n"
        pieces = _splitter.split_text(text)
        kept = pieces[:MAX_CHUNKS_PER_SOURCE]
        dropped += len(pieces) - len(kept)
        for i, piece in enumerate(kept):
            chunks.append(
                Document(
                    page_content=header + piece,
                    metadata={"source": doc["source"], "title": doc.get("title", ""), "kind": doc.get("kind", "company_page"), "position": i},
                )
            )
    if len(chunks) > MAX_CHUNKS:
        dropped += len(chunks) - MAX_CHUNKS
        chunks = chunks[:MAX_CHUNKS]
    return chunks, dropped


async def build_index(documents: list[dict], embedding: Embeddings | None = None) -> IndexResult:
    embedding = embedding or get_embeddings()
    chunks, dropped = await asyncio.to_thread(chunk_documents, documents)
    store = KitVectorStore(embedding)
    await store.aadd_texts([c.page_content for c in chunks], [c.metadata for c in chunks])
    return IndexResult(
        store=store,
        embedding_model=getattr(embedding, "name", type(embedding).__name__),
        sources=len({c.metadata["source"] for c in chunks}),
        chunks=len(chunks),
        dropped_chunks=dropped,
    )


async def retrieve(store: KitVectorStore, queries: list[str], k: int = 4, kinds: list[str] | None = None) -> list[tuple[Document, float]]:
    """Top-k per query, merged and de-duplicated, best score first."""
    best: dict[str, tuple[Document, float]] = {}
    filter = {"kind": kinds} if kinds else None
    for query in queries:
        for doc, score in await store.asimilarity_search_with_score(query, k=k, filter=filter):
            if doc.id not in best or score > best[doc.id][1]:
                best[doc.id] = (doc, score)
    return sorted(best.values(), key=lambda pair: pair[1], reverse=True)


def format_passages(hits: list[tuple[Document, float]], max_chars: int = 6000) -> str:
    """Numbered passages with their source, trimmed to a character budget so a
    prompt stays inside the provider's per-minute token limit."""
    blocks: list[str] = []
    used = 0
    for i, (doc, _score) in enumerate(hits, start=1):
        block = f"[{i}] source: {doc.metadata.get('source')}\n{doc.page_content}"
        if used + len(block) > max_chars:
            break
        blocks.append(block)
        used += len(block)
    return "\n\n".join(blocks)


def sources_of(hits: list[tuple[Document, float]]) -> list[str]:
    return list(dict.fromkeys(doc.metadata.get("source") for doc, _ in hits if doc.metadata.get("source")))
