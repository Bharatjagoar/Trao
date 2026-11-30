import asyncio

import pytest

from app.security.url_validation import validate_external_url


def check(url, **kwargs):
    return asyncio.run(validate_external_url(url, **kwargs))


def test_rejects_unparseable_url():
    result = check("not a url")
    assert not result.ok and result.reason == "URL_INVALID"


def test_rejects_non_http_schemes():
    result = check("ftp://example.com/file")
    assert not result.ok and result.reason == "PROTOCOL_NOT_ALLOWED"


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8080/",
        "http://192.168.1.10/",
        "http://10.0.0.5/",
        "http://172.16.3.4/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://localhost:8099/acme/",
        "http://0.0.0.0/",
    ],
)
def test_blocks_private_and_loopback_targets(url):
    result = check(url)
    assert not result.ok and result.reason == "PRIVATE_ADDRESS_BLOCKED"


def test_allows_localhost_in_batch_cli_mode():
    assert check("http://localhost:8099/acme/", allow_private_networks=True).ok


def test_allows_a_public_ip_literal():
    assert check("http://8.8.8.8/").ok
