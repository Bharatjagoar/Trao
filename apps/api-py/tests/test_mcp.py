"""The MCP server, over both transports."""

import asyncio
import sys

from fastapi.testclient import TestClient
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

from app.research.mcp_client import PROJECT_ROOT, parse_tool_output

MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def test_stdio_server_exposes_tools_and_enforces_ssrf_guard():
    async def scenario():
        client = MultiServerMCPClient({"r": {"transport": "stdio", "command": sys.executable, "args": ["-m", "app.mcp_server"], "cwd": str(PROJECT_ROOT)}})
        async with client.session("r") as session:
            tools = {t.name: t for t in await load_mcp_tools(session)}
            blocked = parse_tool_output(await tools["fetch_page"].ainvoke({"url": "http://127.0.0.1:9/"}))
            return sorted(tools), blocked

    names, blocked = asyncio.run(scenario())
    assert names == ["crawl_company_site", "fetch_page", "search_interview_discussion"]
    assert blocked["error"] == "PRIVATE_ADDRESS_BLOCKED"


def test_http_mount_requires_the_bearer_token(monkeypatch):
    monkeypatch.setenv("MCP_TOKEN", "s3cret-token")
    from app.main import create_app

    with TestClient(create_app(with_db=False)) as client:
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}
        assert client.post("/api/mcp/", json=init, headers=MCP_HEADERS).status_code == 401
        assert client.post("/api/mcp/", json=init, headers={**MCP_HEADERS, "Authorization": "Bearer wrong"}).status_code == 401

        auth = {**MCP_HEADERS, "Authorization": "Bearer s3cret-token"}
        res = client.post("/api/mcp/", json=init, headers=auth)
        assert res.status_code == 200
        assert res.json()["result"]["serverInfo"]["name"] == "trao-research"

        listed = client.post("/api/mcp/", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=auth)
        assert {t["name"] for t in listed.json()["result"]["tools"]} == {"crawl_company_site", "search_interview_discussion", "fetch_page"}


def test_mcp_endpoint_is_closed_without_a_configured_token(monkeypatch):
    monkeypatch.delenv("MCP_TOKEN", raising=False)
    from app.main import create_app

    with TestClient(create_app(with_db=False)) as client:
        assert client.post("/api/mcp/", json={}, headers=MCP_HEADERS).status_code == 401
