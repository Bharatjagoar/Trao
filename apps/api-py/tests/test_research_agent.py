"""Research agent behaviour with a scripted model and fake tools."""

import asyncio
import json

from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

from app.agents.research import build_research_graph

URL = "https://acme.example/"


class ScriptedModel:
    """Stands in for a chat model: returns the queued replies in order."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.seen.append(messages)
        return self.replies.pop(0) if self.replies else AIMessage("done")


def fake_tools(calls):
    async def crawl_company_site(url: str) -> str:
        calls.append(("crawl", url))
        return json.dumps({
            "start_url": url,
            "hiring_page_url": URL + "careers",
            "pages": [
                {"url": URL, "title": "Acme", "text": "Acme makes things. " * 50, "kind": "company_page"},
                {"url": URL + "careers", "title": "Careers", "text": "We interview in three rounds.", "kind": "hiring_page"},
            ],
            "skipped": [{"url": URL + "private", "reason": "ROBOTS_DISALLOWED"}],
        })

    async def search_interview_discussion(company: str) -> str:
        calls.append(("search", company))
        return json.dumps({"query": company, "found": True, "answer": "Three rounds incl. system design.", "results": [{"url": "https://forum.example/acme", "title": "Acme", "content": "Hard questions."}]})

    async def fetch_page(url: str) -> str:
        calls.append(("fetch", url))
        return json.dumps({"url": url, "title": "Interview guide", "text": "Our interview guide."})

    return [StructuredTool.from_function(coroutine=f, name=f.__name__, description=f.__name__) for f in (crawl_company_site, search_interview_discussion, fetch_page)]


def call(name, args, cid):
    return {"name": name, "args": args, "id": cid, "type": "tool_call"}


def run(model, calls, crawl_allowed=True):
    graph = build_research_graph(model, fake_tools(calls))
    return asyncio.run(graph.ainvoke({"company_name": "Acme", "company_url": URL, "crawl_allowed": crawl_allowed, "messages": [("human", "go")], "turns": 0}))


def test_agent_driven_tool_calls_become_documents():
    calls = []
    model = ScriptedModel([
        AIMessage("", tool_calls=[call("crawl_company_site", {"url": URL}, "1"), call("search_interview_discussion", {"company": "Acme"}, "2")]),
        AIMessage("", tool_calls=[call("fetch_page", {"url": URL + "interview-guide"}, "3")]),
        AIMessage("Collected enough."),
    ])
    final = run(model, calls)
    assert calls == [("crawl", URL), ("search", "Acme"), ("fetch", URL + "interview-guide")]
    assert {d["kind"] for d in final["documents"]} == {"company_page", "hiring_page", "discussion", "search_answer"}
    assert all(e["by"] == "agent" and e["status"] == "ok" for e in final["tool_log"])
    assert "Skipped https://acme.example/private: ROBOTS_DISALLOWED" in final["warnings"]


def test_model_sees_compact_observations_not_full_pages():
    calls = []
    model = ScriptedModel([AIMessage("", tool_calls=[call("crawl_company_site", {"url": URL}, "1")]), AIMessage("ok")])
    run(model, calls)
    observation = model.seen[1][-1].content
    assert "Crawled 2 page(s)" in observation
    assert "Acme makes things. Acme makes things." not in observation


def test_policy_blocks_off_site_fetches_and_enforces_budgets():
    calls = []
    model = ScriptedModel([
        AIMessage("", tool_calls=[call("fetch_page", {"url": "http://169.254.169.254/latest/meta-data"}, "1"), call("crawl_company_site", {"url": "https://evil.example/"}, "2")]),
        AIMessage("", tool_calls=[call("crawl_company_site", {"url": URL}, "3")]),
        AIMessage("", tool_calls=[call("crawl_company_site", {"url": URL}, "4")]),
        AIMessage("done"),
    ])
    final = run(model, calls)
    statuses = [(e["tool"], e["status"]) for e in final["tool_log"] if e["by"] == "agent"]
    assert statuses == [("fetch_page", "rejected"), ("crawl_company_site", "rejected"), ("crawl_company_site", "ok"), ("crawl_company_site", "rejected")]
    assert ("crawl", URL) in calls and all("evil" not in str(c) and "169.254" not in str(c) for c in calls)


def test_fallback_runs_tools_the_agent_skipped():
    calls = []
    final = run(ScriptedModel([AIMessage("I already know everything.")]), calls)
    assert calls == [("crawl", URL), ("search", "Acme")]
    assert {e["by"] for e in final["tool_log"]} == {"fallback"}


def test_agent_error_still_produces_research():
    class Broken(ScriptedModel):
        async def ainvoke(self, messages):
            raise RuntimeError("provider down")

    calls = []
    final = run(Broken([]), calls)
    assert calls == [("crawl", URL), ("search", "Acme")]
    assert any("Research agent stopped early" in w for w in final["warnings"])


def test_invalid_company_url_disables_crawling():
    calls = []
    final = run(ScriptedModel([AIMessage("", tool_calls=[call("crawl_company_site", {"url": URL}, "1")]), AIMessage("ok")]), calls, crawl_allowed=False)
    assert calls == [("search", "Acme")]
    assert final["tool_log"][0]["status"] == "rejected"


def test_off_topic_search_results_are_discarded():
    from app.agents.research import _absorb

    data = {
        "query": "Acme",
        "answer": "",
        "results": [
            {"url": "https://forum.example/acme-interview", "title": "Acme interview", "content": "Rounds..."},
            {"url": "https://jobs.example/xai", "title": "xAI interview questions", "content": "Unrelated."},
        ],
    }
    update, observation = _absorb("search_interview_discussion", {"company": "Acme"}, data)
    assert [d["source"] for d in update["documents"]] == ["https://forum.example/acme-interview"]
    assert "1 off-topic result(s) discarded" in observation


def test_broken_mcp_session_falls_back_to_in_process_tools(monkeypatch):
    from contextlib import asynccontextmanager

    from app.agents import research as r

    @asynccontextmanager
    async def broken_session(allow_private_networks):
        yield fake_tools([]), "mcp/streamable_http"
        raise ExceptionGroup("unhandled errors in a TaskGroup", [TimeoutError("read timed out")])

    calls = []
    monkeypatch.setattr(r, "research_tools_session", broken_session)
    monkeypatch.setattr(r, "local_tools", lambda allow: fake_tools(calls))
    outcome = asyncio.run(r.run_research("Acme", URL, llm=ScriptedModel([AIMessage("nothing to add")])))
    assert outcome.transport == "in-process (fallback)"
    assert calls == [("crawl", URL), ("search", "Acme")]
    assert any("MCP connection failed during research (TimeoutError)" in w for w in outcome.warnings)
