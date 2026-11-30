"""Searches for public discussion of a company's interview process via Tavily.

A missing API key or an empty search is not an error: it produces an honest
"nothing found" result instead of failing the run."""

import os
from dataclasses import dataclass, field

import httpx

from app.util.retry import with_retry

TAVILY_URL = "https://api.tavily.com/search"


@dataclass
class SearchHit:
    url: str
    title: str
    content: str


@dataclass
class Discussion:
    found: bool
    summary: str = ""
    sources: list[str] = field(default_factory=list)
    answer: str = ""
    results: list[SearchHit] = field(default_factory=list)


class _RateLimited(Exception):
    pass


async def search_public_discussion(company_name: str) -> Discussion:
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key or not company_name.strip():
        return Discussion(found=False)

    query = f"{company_name} interview process questions experience"

    async def call() -> dict:
        async with httpx.AsyncClient(timeout=20.0) as client:
            res = await client.post(
                TAVILY_URL,
                json={
                    "api_key": api_key,
                    "query": query,
                    "max_results": 5,
                    "search_depth": "basic",
                    "include_answer": True,
                },
            )
        if res.status_code == 429:
            raise _RateLimited()
        res.raise_for_status()
        return res.json()

    try:
        data = await with_retry(call, retries=2, base_delay=1.5, is_retryable=lambda e: isinstance(e, _RateLimited))
    except Exception:
        return Discussion(found=False)

    results = data.get("results") or []
    sources = [r["url"] for r in results if r.get("url")]
    answer = (data.get("answer") or "").strip()
    summary = answer or "\n\n".join(r.get("content", "") for r in results)[:4000]
    hits = [SearchHit(r["url"], r.get("title") or "", r.get("content") or "") for r in results if r.get("url")]
    return Discussion(found=bool(sources or summary), summary=summary, sources=sources, answer=answer, results=hits)
