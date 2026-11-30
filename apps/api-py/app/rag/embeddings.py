"""Embedding providers.

GeminiEmbeddings is the real one (gemini-embedding-001 over the REST API, so
nothing heavy runs on the box). HashingEmbeddings is a dependency-free lexical
fallback used when no key is configured, and in tests: worse recall, but the
retrieval path keeps working end to end."""

import asyncio
import hashlib
import math
import os
import re

import httpx
from langchain_core.embeddings import Embeddings

from app.util.retry import with_retry

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"
BATCH_SIZE = 100


def _normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class EmbeddingError(Exception):
    pass


class _RateLimited(Exception):
    pass


# Query embeddings are cached per process: several graph nodes and repeated
# searches ask the same question, and the free tier is metered per text.
_QUERY_CACHE: dict[tuple[str, str], list[float]] = {}
_QUERY_CACHE_MAX = 512


def _retry_delay(res: httpx.Response) -> float:
    """Gemini says how long to back off in error.details[].retryDelay ("17s")."""
    try:
        for detail in res.json().get("error", {}).get("details", []):
            delay = str(detail.get("retryDelay", ""))
            if delay.endswith("s"):
                return min(float(delay[:-1]), 60.0)
    except ValueError:
        pass
    return 5.0


class GeminiEmbeddings(Embeddings):
    def __init__(self, api_key: str, model: str = "gemini-embedding-001", dimensions: int = 768) -> None:
        self.api_key = api_key
        self.model = model
        self.dimensions = dimensions

    @property
    def name(self) -> str:
        return f"gemini:{self.model}:{self.dimensions}"

    async def _embed(self, texts: list[str], task_type: str) -> list[list[float]]:
        vectors: list[list[float]] = []
        async with httpx.AsyncClient(timeout=60.0) as client:
            for start in range(0, len(texts), BATCH_SIZE):
                batch = texts[start : start + BATCH_SIZE]
                body = {
                    "requests": [
                        {
                            "model": f"models/{self.model}",
                            "content": {"parts": [{"text": t}]},
                            "taskType": task_type,
                            "outputDimensionality": self.dimensions,
                        }
                        for t in batch
                    ]
                }

                async def call():
                    res = await client.post(
                        GEMINI_URL.format(model=self.model),
                        json=body,
                        headers={"x-goog-api-key": self.api_key},
                    )
                    if res.status_code == 429:
                        await asyncio.sleep(_retry_delay(res))
                        raise _RateLimited()
                    if res.status_code >= 400:
                        raise EmbeddingError(f"EMBEDDING_HTTP_{res.status_code}: {res.text[:200]}")
                    return res.json()

                data = await with_retry(call, retries=4, base_delay=1.0, is_retryable=lambda e: isinstance(e, _RateLimited))
                # Vectors truncated below 3072 dims aren't unit length; normalise
                # so a dot product is a cosine similarity.
                vectors += [_normalize(e["values"]) for e in data["embeddings"]]
        return vectors

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return await self._embed(texts, "RETRIEVAL_DOCUMENT")

    async def aembed_query(self, text: str) -> list[float]:
        key = (self.name, text)
        if key not in _QUERY_CACHE:
            if len(_QUERY_CACHE) >= _QUERY_CACHE_MAX:
                _QUERY_CACHE.pop(next(iter(_QUERY_CACHE)))
            _QUERY_CACHE[key] = (await self._embed([text], "RETRIEVAL_QUERY"))[0]
        return _QUERY_CACHE[key]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return asyncio.run(self.aembed_documents(texts))

    def embed_query(self, text: str) -> list[float]:
        return asyncio.run(self.aembed_query(text))


_TOKEN = re.compile(r"[a-z0-9]+")


class HashingEmbeddings(Embeddings):
    """Feature-hashed bag of words (unigrams + bigrams), L2-normalised."""

    def __init__(self, dimensions: int = 512) -> None:
        self.dimensions = dimensions

    @property
    def name(self) -> str:
        return f"hashing:{self.dimensions}"

    def _vector(self, text: str) -> list[float]:
        tokens = _TOKEN.findall(text.lower())
        features = tokens + [f"{a} {b}" for a, b in zip(tokens, tokens[1:])]
        vec = [0.0] * self.dimensions
        for feature in features:
            digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dimensions
            vec[idx] += 1.0 if digest[4] & 1 else -1.0
        return _normalize(vec)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed_documents(texts)

    async def aembed_query(self, text: str) -> list[float]:
        return self.embed_query(text)


def get_embeddings(name: str | None = None) -> Embeddings:
    """The configured provider, or the one a stored index was built with."""
    if name and name.startswith("hashing:"):
        return HashingEmbeddings(int(name.split(":")[1]))
    api_key = os.getenv("GEMINI_API_KEY")
    if name and name.startswith("gemini:"):
        _, model, dims = name.split(":")
        if not api_key:
            raise EmbeddingError("GEMINI_API_KEY is not set")
        return GeminiEmbeddings(api_key, model, int(dims))
    if api_key:
        return GeminiEmbeddings(api_key, os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001"))
    return HashingEmbeddings()
