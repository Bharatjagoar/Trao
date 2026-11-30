"""SSRF guard for any URL the server is asked to fetch."""

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlparse

ALLOWED_SCHEMES = {"http", "https"}
LOCAL_HOSTNAMES = {"localhost", "0.0.0.0"}


@dataclass
class UrlCheck:
    ok: bool
    url: str | None = None
    reason: str | None = None


def is_private_address(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_unspecified
        or addr.is_multicast
    )


def _hostname(url: str) -> str | None:
    try:
        return urlparse(url).hostname
    except ValueError:
        return None


async def validate_external_url(value: str, *, allow_private_networks: bool = False) -> UrlCheck:
    """Rejects non-http(s) schemes, and resolves the hostname so requests aimed
    at private or loopback networks are refused. The batch CLI passes
    allow_private_networks=True to reach local fixture servers."""
    try:
        parsed = urlparse(value)
        port = parsed.port  # raises on a malformed port
    except (ValueError, TypeError):
        return UrlCheck(False, reason="URL_INVALID")
    del port

    if not parsed.scheme:
        return UrlCheck(False, reason="URL_INVALID")
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        return UrlCheck(False, reason="PROTOCOL_NOT_ALLOWED")

    hostname = parsed.hostname
    if not hostname:
        return UrlCheck(False, reason="URL_INVALID")

    if allow_private_networks:
        return UrlCheck(True, url=value)

    if hostname in LOCAL_HOSTNAMES or hostname.endswith(".localhost"):
        return UrlCheck(False, reason="PRIVATE_ADDRESS_BLOCKED")

    try:
        ipaddress.ip_address(hostname)
        is_literal = True
    except ValueError:
        is_literal = False

    if is_literal:
        if is_private_address(hostname):
            return UrlCheck(False, reason="PRIVATE_ADDRESS_BLOCKED")
        return UrlCheck(True, url=value)

    try:
        infos = await asyncio.get_running_loop().getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError):
        return UrlCheck(False, reason="DNS_RESOLUTION_FAILED")

    if any(is_private_address(info[4][0]) for info in infos):
        return UrlCheck(False, reason="PRIVATE_ADDRESS_BLOCKED")

    return UrlCheck(True, url=value)
