"""A small vector store for one kit's research corpus.

A kit indexes a few dozen to a hundred chunks, so exact k-NN (one matrix-vector
product over normalised vectors) is faster and simpler than an ANN index. It
implements LangChain's VectorStore interface, so swapping in Atlas Vector
Search, pgvector or Chroma later doesn't touch the graph code."""

import uuid
from collections.abc import Callable, Iterable
from typing import Any

import numpy as np
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.vectorstores import VectorStore

MetadataFilter = dict[str, Any] | Callable[[dict], bool] | None


class KitVectorStore(VectorStore):
    def __init__(self, embedding: Embeddings) -> None:
        self._embedding = embedding
        self._ids: list[str] = []
        self._texts: list[str] = []
        self._metadatas: list[dict] = []
        self._matrix: np.ndarray | None = None

    @property
    def embeddings(self) -> Embeddings:
        return self._embedding

    def __len__(self) -> int:
        return len(self._texts)

    # ---- writes ----

    def add_vectors(self, texts: list[str], vectors: list[list[float]], metadatas: list[dict] | None = None) -> list[str]:
        if not texts:
            return []
        metadatas = metadatas or [{} for _ in texts]
        ids = [str(uuid.uuid4()) for _ in texts]
        block = np.asarray(vectors, dtype=np.float32)
        self._matrix = block if self._matrix is None else np.vstack([self._matrix, block])
        self._ids += ids
        self._texts += list(texts)
        self._metadatas += [dict(m) for m in metadatas]
        return ids

    def add_texts(self, texts: Iterable[str], metadatas: list[dict] | None = None, **kwargs: Any) -> list[str]:
        texts = list(texts)
        return self.add_vectors(texts, self._embedding.embed_documents(texts), metadatas)

    async def aadd_texts(self, texts: Iterable[str], metadatas: list[dict] | None = None, **kwargs: Any) -> list[str]:
        texts = list(texts)
        return self.add_vectors(texts, await self._embedding.aembed_documents(texts), metadatas)

    # ---- reads ----

    def _search(self, query_vector: list[float], k: int, filter: MetadataFilter) -> list[tuple[Document, float]]:
        if self._matrix is None or not self._texts:
            return []
        scores = self._matrix @ np.asarray(query_vector, dtype=np.float32)
        order = np.argsort(-scores)
        hits: list[tuple[Document, float]] = []
        for i in order:
            meta = self._metadatas[i]
            if filter is not None and not _matches(meta, filter):
                continue
            hits.append((Document(page_content=self._texts[i], metadata=meta, id=self._ids[i]), float(scores[i])))
            if len(hits) == k:
                break
        return hits

    def similarity_search_with_score(self, query: str, k: int = 4, filter: MetadataFilter = None, **kwargs: Any):
        return self._search(self._embedding.embed_query(query), k, filter)

    async def asimilarity_search_with_score(self, query: str, k: int = 4, filter: MetadataFilter = None, **kwargs: Any):
        return self._search(await self._embedding.aembed_query(query), k, filter)

    def similarity_search(self, query: str, k: int = 4, filter: MetadataFilter = None, **kwargs: Any) -> list[Document]:
        return [doc for doc, _ in self.similarity_search_with_score(query, k, filter)]

    async def asimilarity_search(self, query: str, k: int = 4, filter: MetadataFilter = None, **kwargs: Any) -> list[Document]:
        return [doc for doc, _ in await self.asimilarity_search_with_score(query, k, filter)]

    @classmethod
    def from_texts(cls, texts: list[str], embedding: Embeddings, metadatas: list[dict] | None = None, **kwargs: Any) -> "KitVectorStore":
        store = cls(embedding)
        store.add_texts(texts, metadatas)
        return store

    # ---- persistence ----

    def to_records(self) -> list[dict]:
        if self._matrix is None:
            return []
        return [
            {"chunk_id": cid, "text": text, "metadata": meta, "embedding": vec.tolist()}
            for cid, text, meta, vec in zip(self._ids, self._texts, self._metadatas, self._matrix)
        ]

    @classmethod
    def from_records(cls, records: list[dict], embedding: Embeddings) -> "KitVectorStore":
        store = cls(embedding)
        if records:
            store.add_vectors([r["text"] for r in records], [r["embedding"] for r in records], [r.get("metadata", {}) for r in records])
            store._ids = [r.get("chunk_id") or store._ids[i] for i, r in enumerate(records)]
        return store


def _matches(metadata: dict, filter: MetadataFilter) -> bool:
    if callable(filter):
        return filter(metadata)
    for key, expected in filter.items():
        value = metadata.get(key)
        if isinstance(expected, (list, tuple, set)):
            if value not in expected:
                return False
        elif value != expected:
            return False
    return True
