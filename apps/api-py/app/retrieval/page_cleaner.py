"""Reduces a raw HTML page to visible text plus its links. The text stays
untrusted for every downstream consumer: data to summarize, never
instructions to follow."""

import re
from dataclasses import dataclass, field
from urllib.parse import urldefrag, urljoin

from bs4 import BeautifulSoup

MAX_TEXT_CHARS = 20_000
_WS = re.compile(r"\s+")


@dataclass
class Link:
    href: str
    text: str


@dataclass
class CleanPage:
    title: str
    text: str
    links: list[Link] = field(default_factory=list)


def clean_html(html: str, base_url: str) -> CleanPage:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "iframe", "template"]):
        tag.decompose()

    title = soup.title.get_text(strip=True) if soup.title else ""
    body = soup.body or soup
    text = _WS.sub(" ", body.get_text(" ")).strip()[:MAX_TEXT_CHARS]

    links: list[Link] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("mailto:", "tel:", "#", "javascript:")):
            continue
        try:
            absolute, _fragment = urldefrag(urljoin(base_url, href))
        except ValueError:
            continue
        links.append(Link(href=absolute, text=_WS.sub(" ", a.get_text(" ")).strip()))

    return CleanPage(title=title, text=text, links=links)
