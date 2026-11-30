"""HTTP fetching for untrusted external pages.

Every hop of a redirect chain is re-validated against the SSRF guard, so a
public page can't bounce the crawler onto an internal address. Responses are
size-capped, content-type restricted and time-limited. The returned body is
still untrusted: callers must treat it as data, never as instructions."""

from dataclasses import dataclass
from urllib.parse import urljoin

import httpx

from app.security.url_validation import validate_external_url

MAX_BYTES = 2 * 1024 * 1024
ALLOWED_CONTENT_TYPES = ("text/html", "text/plain", "application/xhtml+xml")
TIMEOUT_SECONDS = 10.0
MAX_REDIRECTS = 5
DEFAULT_USER_AGENT = "TraoInterviewPrepBot/1.0 (+research; respects robots.txt)"


@dataclass
class FetchResult:
    ok: bool
    status: int | None = None
    content_type: str = ""
    body: str | None = None
    reason: str | None = None
    final_url: str | None = None


async def safe_fetch(
    url: str,
    *,
    allow_private_networks: bool = False,
    user_agent: str = DEFAULT_USER_AGENT,
    client: httpx.AsyncClient | None = None,
) -> FetchResult:
    owns_client = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False)
    try:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            check = await validate_external_url(current, allow_private_networks=allow_private_networks)
            if not check.ok:
                return FetchResult(False, reason=check.reason or "URL_INVALID")

            result = await _fetch_once(client, current, user_agent)
            if isinstance(result, str):  # a redirect target
                current = urljoin(current, result)
                continue
            result.final_url = current
            return result
        return FetchResult(False, reason="TOO_MANY_REDIRECTS")
    except httpx.TimeoutException:
        return FetchResult(False, reason="TIMEOUT")
    except (httpx.HTTPError, UnicodeError, ValueError):
        return FetchResult(False, reason="FETCH_FAILED")
    finally:
        if owns_client:
            await client.aclose()


async def _fetch_once(client: httpx.AsyncClient, url: str, user_agent: str) -> FetchResult | str:
    async with client.stream("GET", url, headers={"User-Agent": user_agent}) as res:
        if res.is_redirect and "location" in res.headers:
            return res.headers["location"]

        content_type = res.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type and not content_type.startswith(ALLOWED_CONTENT_TYPES):
            return FetchResult(False, status=res.status_code, content_type=content_type, reason="UNSUPPORTED_CONTENT_TYPE")

        declared = res.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_BYTES:
            return FetchResult(False, status=res.status_code, reason="CONTENT_TOO_LARGE")

        if res.status_code >= 400:
            return FetchResult(False, status=res.status_code, reason=f"HTTP_{res.status_code}")

        chunks: list[bytes] = []
        received = 0
        async for chunk in res.aiter_bytes():
            received += len(chunk)
            if received > MAX_BYTES:
                return FetchResult(False, status=res.status_code, reason="CONTENT_TOO_LARGE")
            chunks.append(chunk)

        encoding = res.charset_encoding or "utf-8"
        body = b"".join(chunks).decode(encoding, errors="replace")
        return FetchResult(True, status=res.status_code, content_type=content_type, body=body)
