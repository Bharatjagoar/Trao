"""Breadth-first crawl of a company site from its homepage.

Links are ranked by keyword relevance instead of assuming a fixed path such as
/careers. Same-origin only, robots.txt-respecting and rate-limited; a page
that can't be fetched is recorded as skipped, not treated as fatal."""

import asyncio
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

from app.retrieval.page_cleaner import CleanPage, Link, clean_html
from app.security.fetch_safe import TIMEOUT_SECONDS, safe_fetch
from app.security.robots import is_allowed_by_robots

HIRING_KEYWORDS = [
    "career", "careers", "job", "jobs", "hiring", "join-us", "join us", "work-with-us",
    "life-at", "culture", "interview", "handbook", "engineering-blog", "recruiting",
    "openings", "positions",
]
ABOUT_KEYWORDS = ["about", "company", "mission", "who-we-are", "our-story", "team"]

MAX_PAGES = 12
MAX_LINKS_PER_PAGE = 6
CRAWL_DELAY_SECONDS = 0.35


@dataclass
class Skipped:
    url: str
    reason: str


@dataclass
class CrawledPage:
    url: str
    title: str
    text: str
    hiring_score: int
    about_score: int


@dataclass
class CrawlResult:
    homepage_url: str
    pages: list[CrawledPage] = field(default_factory=list)
    pages_used: list[str] = field(default_factory=list)
    about_text: str = ""
    about_source_url: str | None = None
    hiring_page_url: str | None = None
    hiring_text: str | None = None
    skipped: list[Skipped] = field(default_factory=list)


def origin_of(url: str) -> str:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    default_port = {"http": 80, "https": 443}.get(scheme)
    port = f":{parsed.port}" if parsed.port and parsed.port != default_port else ""
    return f"{scheme}://{host}{port}"


def score_against(href: str, text: str, keywords: list[str]) -> int:
    hay = f"{href} {text}".lower()
    return sum(1 for kw in keywords if kw in hay)


def rank_links(links: list[Link], origin: str, seen: set[str]) -> list[Link]:
    candidates = []
    for link in links:
        try:
            if origin_of(link.href) != origin or link.href in seen:
                continue
        except ValueError:
            continue
        score = max(score_against(link.href, link.text, HIRING_KEYWORDS) * 2, score_against(link.href, link.text, ABOUT_KEYWORDS))
        candidates.append((score, link))
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    return [link for _, link in candidates]


async def crawl_company_site(start_url: str, *, allow_private_networks: bool = False) -> CrawlResult:
    origin = origin_of(start_url)
    result = CrawlResult(homepage_url=start_url)
    visited: set[str] = set()
    queued: set[str] = {start_url}
    queue: deque[str] = deque([start_url])

    homepage: CleanPage | None = None
    best_hiring: tuple[int, str, CleanPage] | None = None
    best_about: tuple[int, str, CleanPage] | None = None

    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
        while queue and len(visited) < MAX_PAGES:
            url = queue.popleft()
            if url in visited:
                continue
            visited.add(url)

            try:
                allowed = await is_allowed_by_robots(url, allow_private_networks=allow_private_networks)
            except Exception:
                allowed = True
            if not allowed:
                result.skipped.append(Skipped(url, "ROBOTS_DISALLOWED"))
                continue

            if len(visited) > 1:
                await asyncio.sleep(CRAWL_DELAY_SECONDS)

            res = await safe_fetch(url, allow_private_networks=allow_private_networks, client=client)
            if not res.ok or not res.body:
                result.skipped.append(Skipped(url, res.reason or "FETCH_FAILED"))
                continue

            # Parsing is CPU-bound; a worker thread keeps the event loop serving other requests.
            page = await asyncio.to_thread(clean_html, res.body, res.final_url or url)
            result.pages_used.append(url)
            if homepage is None:
                homepage = page

            hiring_score = score_against(url, page.title, HIRING_KEYWORDS)
            about_score = score_against(url, page.title, ABOUT_KEYWORDS)
            result.pages.append(CrawledPage(url, page.title, page.text, hiring_score, about_score))
            if hiring_score > 0 and (best_hiring is None or hiring_score > best_hiring[0]):
                best_hiring = (hiring_score, url, page)

            if about_score > 0 and (best_about is None or about_score > best_about[0]):
                best_about = (about_score, url, page)

            for link in rank_links(page.links, origin, visited | queued)[:MAX_LINKS_PER_PAGE]:
                queue.append(link.href)
                queued.add(link.href)

    if best_about:
        result.about_text = best_about[2].text
        result.about_source_url = best_about[1]
    elif homepage:
        result.about_text = homepage.text
        result.about_source_url = start_url
    if best_hiring:
        result.hiring_page_url = best_hiring[1]
        result.hiring_text = best_hiring[2].text
    return result
