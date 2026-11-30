"""Connects to the trao-research MCP server and hands its tools to LangChain.

With MCP_SERVER_URL set (production), the API talks to the server mounted in
its own process over streamable HTTP. Otherwise (CLI, local dev) the server is
spawned as a stdio subprocess. If neither works, the same tool functions are
wrapped in-process so a run degrades instead of failing."""

import json
import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

from langchain_core.tools import BaseTool, StructuredTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

from app.research import tools as research_tools

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TOOL_CALL_TIMEOUT = 300


def connection(allow_private_networks: bool) -> dict:
    url, token = os.getenv("MCP_SERVER_URL"), os.getenv("MCP_TOKEN")
    # The HTTP server always blocks private networks, so runs that need them
    # (fixture sites in the batch CLI) get their own stdio server.
    if url and token and not allow_private_networks:
        headers = {"Authorization": f"Bearer {token}"}
        # The server answers each call with one JSON response, so the read
        # timeout bounds a whole tool call; a 12-page crawl can be slow.
        return {
            "transport": "streamable_http",
            "url": url,
            "headers": headers,
            "timeout": timedelta(seconds=TOOL_CALL_TIMEOUT),
            "sse_read_timeout": timedelta(seconds=TOOL_CALL_TIMEOUT),
        }
    env = {**os.environ, "MCP_ALLOW_PRIVATE_NETWORKS": "1" if allow_private_networks else "0"}
    return {"transport": "stdio", "command": sys.executable, "args": ["-m", "app.mcp_server"], "env": env, "cwd": str(PROJECT_ROOT)}


@asynccontextmanager
async def research_tools_session(allow_private_networks: bool) -> AsyncIterator[tuple[list[BaseTool], str]]:
    """Yields (tools, transport) with an MCP session held open for the whole run."""
    conn = connection(allow_private_networks)
    client = MultiServerMCPClient({"trao-research": conn})
    try:
        session_cm = client.session("trao-research")
        session = await session_cm.__aenter__()
    except Exception as err:
        log.warning("MCP server unavailable (%s); using in-process research tools", err)
        yield local_tools(allow_private_networks), "in-process"
        return
    try:
        yield await load_mcp_tools(session), f"mcp/{conn['transport']}"
    finally:
        await session_cm.__aexit__(None, None, None)


def local_tools(allow_private_networks: bool) -> list[BaseTool]:
    async def crawl_company_site(url: str) -> str:
        return json.dumps(await research_tools.crawl_site(url, allow_private_networks=allow_private_networks))

    async def search_interview_discussion(company: str) -> str:
        return json.dumps(await research_tools.search_discussion(company))

    async def fetch_page(url: str) -> str:
        return json.dumps(await research_tools.fetch_single_page(url, allow_private_networks=allow_private_networks))

    return [
        StructuredTool.from_function(coroutine=fn, name=fn.__name__, description=fn.__name__.replace("_", " "))
        for fn in (crawl_company_site, search_interview_discussion, fetch_page)
    ]


def parse_tool_output(output) -> dict:
    """MCP tools come back as a list of content blocks holding JSON text."""
    if isinstance(output, tuple):
        output = output[0]
    if isinstance(output, list):
        output = "".join(block.get("text", "") if isinstance(block, dict) else str(block) for block in output)
    if isinstance(output, dict):
        return output
    try:
        return json.loads(output)
    except (TypeError, ValueError):
        return {"error": f"unparseable tool output: {str(output)[:200]}"}
