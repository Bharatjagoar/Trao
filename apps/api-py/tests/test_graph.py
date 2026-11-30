"""The kit graph end to end, with the LLM calls and research replaced by fakes."""

import asyncio

import pytest

from app.agents.research import ResearchOutcome
from app.llm.prompts.company_brief import Brief
from app.llm.prompts.extract_requirements import ExtractedRequirement, ExtractedRole
from app.llm.prompts.generate_flashcards import GeneratedCard
from app.llm.prompts.generate_questions import GeneratedQuestion
from app.pipeline import graph as g


@pytest.fixture
def fakes(monkeypatch):
    log = {"question_calls": [], "brief_passages": None}

    async def extract(jd):
        return ExtractedRole(
            title="Backend Engineer",
            seniority="Mid",
            responsibilities=["Build APIs"],
            requirements=[
                ExtractedRequirement(text="Python", kind="technical", priority="must"),
                ExtractedRequirement(text="Kafka", kind="technical", priority="must"),
                ExtractedRequirement(text="Mentoring", kind="behavioural", priority="nice"),
            ],
        )

    async def research(company_name, company_url, **kwargs):
        return ResearchOutcome(
            documents=[
                {"source": company_url, "title": "Acme", "kind": "company_page", "text": "Acme runs a real-time payments platform."},
                {"source": company_url + "careers", "title": "Careers", "kind": "hiring_page", "text": "Rounds: coding, then a system design interview."},
            ],
            pages_used=[company_url, company_url + "careers"],
            hiring_page_url=company_url + "careers",
            tool_log=[{"tool": "crawl_company_site", "args": {}, "status": "ok", "by": "agent", "note": ""}],
            transport="test",
        )

    async def brief(company, passages):
        log["brief_passages"] = passages
        return Brief(summary="Acme does payments.", what_they_do="Payments.")

    async def questions(requirements, category, role, context=""):
        log["question_calls"].append((category, [r["id"] for r in requirements], context))
        # Batch calls "forget" r2, so only the targeted gap-filling call
        # (which asks for r2 alone) can cover it.
        if len(requirements) > 1:
            requirements = [r for r in requirements if r["id"] != "r2"]
        return [GeneratedQuestion(prompt=f"Q on {r['text']}", answer_outline="A", difficulty=2, requirement_ids=[r["id"]]) for r in requirements]

    async def cards(requirements):
        return [GeneratedCard(front=r["text"], back="b", requirement_ids=[r["id"]]) for r in requirements]

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(g, "extract_requirements", extract)
    monkeypatch.setattr(g, "run_research", research)
    monkeypatch.setattr(g, "chat_model", lambda: None)
    monkeypatch.setattr(g, "generate_company_brief", brief)
    monkeypatch.setattr(g, "generate_questions_for_requirements", questions)
    monkeypatch.setattr(g, "generate_flashcards", cards)
    return log


def generate():
    return asyncio.run(g.generate_kit("Backend engineer with Python and Kafka", "https://acme.example/", 3))


def test_graph_produces_a_valid_kit(fakes):
    result = generate()
    kit = result["kit"]
    assert kit["role"]["title"] == "Backend Engineer"
    assert len(kit["schedule"]["days"]) == 3
    assert kit["company_brief"]["sources"][0].startswith("https://acme.example/")
    assert result["index"].chunks == 2


def test_coverage_gap_is_closed_through_the_conditional_edge(fakes):
    result = generate()
    nodes = [n["node"] for n in result["trace"]]
    assert nodes.count("check_coverage") == 2
    assert "close_gaps" in nodes
    assert result["kit"]["coverage"] == {"uncovered_requirement_ids": [], "passes": 2}
    gap_call = [c for c in fakes["question_calls"] if c[0] == "technical"][-1]
    assert gap_call[1] == ["r2"]


def test_system_design_round_found_in_retrieved_hiring_material(fakes):
    result = generate()
    assert any(q["category"] == "system-design" for q in result["kit"]["questions"])


def test_prompts_receive_retrieved_passages(fakes):
    generate()
    assert "source: https://acme.example/" in fakes["brief_passages"]
    technical_context = fakes["question_calls"][0][2]
    assert "[1] source:" in technical_context


def test_trace_and_research_metadata(fakes):
    result = generate()
    nodes = [n["node"] for n in result["trace"]]
    assert nodes[:2] == ["extract_requirements", "research"] or set(nodes[:2]) == {"extract_requirements", "research"}
    assert nodes[-1] == "assemble"
    assert result["research"]["index"]["embeddingModel"].startswith("hashing:")
    assert result["research"]["toolCalls"][0]["tool"] == "crawl_company_site"


def test_coverage_loop_gives_up_after_max_passes(fakes, monkeypatch):
    async def never_covers(requirements, category, role, context=""):
        return [GeneratedQuestion(prompt="Q", answer_outline="A", difficulty=1, requirement_ids=[requirements[0]["id"]])] if category == "behavioural" else []

    monkeypatch.setattr(g, "generate_questions_for_requirements", never_covers)
    result = generate()
    assert result["kit"]["coverage"]["uncovered_requirement_ids"] == ["r1", "r2"]
    assert any("remain uncovered" in w for w in result["warnings"])
