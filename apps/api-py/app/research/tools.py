"""Research tool implementations, shared by the MCP server and the fallback
path. Each returns plain JSON-serialisable data."""

import asyncio

from app.retrieval.crawler import crawl_company_site
from app.retrieval.page_cleaner import clean_html
from app.retrieval.public_discussion import search_public_discussion
from app.security.fetch_safe import safe_fetch
from app.security.robots import is_allowed_by_robots

MAX_PAGE_CHARS = 20_000


async def crawl_site(url: str, *, allow_private_networks: bool = False) -> dict:
    result = await crawl_company_site(url, allow_private_networks=allow_private_networks)
    return {
        "start_url": url,
        "hiring_page_url": result.hiring_page_url,
        "pages": [
            {
                "url": p.url,
                "title": p.title,
                "text": p.text[:MAX_PAGE_CHARS],
                "kind": "hiring_page" if p.hiring_score > 0 else "company_page",
            }
            for p in result.pages
        ],
        "skipped": [{"url": s.url, "reason": s.reason} for s in result.skipped],
    }


async def search_discussion(company: str) -> dict:
    found = await search_public_discussion(company)
    return {
        "query": company,
        "found": found.found,
        "answer": found.answer,
        "results": [{"url": h.url, "title": h.title, "content": h.content} for h in found.results],
    }


async def fetch_single_page(url: str, *, allow_private_networks: bool = False) -> dict:
    if not await is_allowed_by_robots(url, allow_private_networks=allow_private_networks):
        return {"url": url, "error": "ROBOTS_DISALLOWED"}
    res = await safe_fetch(url, allow_private_networks=allow_private_networks)
    if not res.ok or not res.body:
        return {"url": url, "error": res.reason or "FETCH_FAILED"}
    page = await asyncio.to_thread(clean_html, res.body, res.final_url or url)
    return {"url": url, "title": page.title, "text": page.text[:MAX_PAGE_CHARS]}
