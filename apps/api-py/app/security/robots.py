"""robots.txt compliance for the crawler. A missing or unreachable robots.txt
is treated as "allow" (the conventional default)."""

from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

from app.security.fetch_safe import safe_fetch

USER_AGENT = "TraoInterviewPrepBot"

_cache: dict[str, RobotFileParser | None] = {}


async def is_allowed_by_robots(url: str, *, allow_private_networks: bool = False) -> bool:
    parsed = urlparse(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"

    if robots_url not in _cache:
        res = await safe_fetch(robots_url, allow_private_networks=allow_private_networks)
        if res.ok and res.body:
            parser = RobotFileParser(robots_url)
            parser.parse(res.body.splitlines())
            _cache[robots_url] = parser
        else:
            _cache[robots_url] = None

    parser = _cache[robots_url]
    if parser is None:
        return True
    return parser.can_fetch(USER_AGENT, url)


def clear_robots_cache() -> None:
    _cache.clear()
