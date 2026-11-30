"""The kit-generation workflow as a LangGraph StateGraph.

    START ──▶ extract_requirements ──────────────────────▶ generate_flashcards ──┐
      │                    │                                                      │
      └──▶ research ──▶ build_index ──▶ write_brief ─────────────────────────────┤
          (agent +     (chunk +            │                                      ├──▶ assemble ──▶ END
           MCP tools)   embed)             ▼                                      │
                                 generate_questions ──▶ check_coverage ──done──▶ coverage_done
                                                          │      ▲
                                                gaps left ▼      │
                                                       close_gaps ┘

generate_questions waits for both extract_requirements and build_index;
assemble waits for write_brief, generate_flashcards and coverage_done.

Requirement extraction and company research run in parallel. Every
generation node retrieves only the passages it needs from the kit's vector
index. Coverage is checked in code, not by the model: a conditional edge
sends uncovered requirements back for targeted regeneration, at most
MAX_COVERAGE_PASSES times. The HTTP API and the batch CLI both run this graph."""

import logging
import operator
import re
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Annotated, Any, TypedDict
from urllib.parse import urlparse

from langgraph.graph import END, START, StateGraph

from app.agents.research import run_research
from app.llm.client import chat_model
from app.llm.prompts.company_brief import generate_company_brief
from app.llm.prompts.extract_requirements import ExtractedRole, extract_requirements
from app.llm.prompts.generate_flashcards import generate_flashcards
from app.llm.prompts.generate_questions import GeneratedQuestion, generate_questions_for_requirements
from app.pipeline.context import brief_passages, category_context, hiring_process_context
from app.rag.embeddings import EmbeddingError, HashingEmbeddings
from app.rag.indexer import IndexResult, build_index
from app.scheduling.coverage import find_uncovered_must_haves, find_uncovered_requirements
from app.scheduling.scheduler import build_schedule
from app.schema.kit_schema import validate_kit
from app.security.url_validation import validate_external_url

log = logging.getLogger(__name__)

MAX_COVERAGE_PASSES = 3
KIND_TO_CATEGORY = {"technical": "technical", "behavioural": "behavioural", "domain": "company-fit"}
SYSTEM_DESIGN = re.compile(r"system[\s-]?design", re.I)


class KitValidationError(Exception):
    pass


class KitState(TypedDict, total=False):
    # inputs
    jd: str
    company_url: str
    days: int
    allow_private_networks: bool
    # accumulated by several nodes, possibly in parallel
    warnings: Annotated[list[str], operator.add]
    trace: Annotated[list[dict], operator.add]
    # extract_requirements
    extracted: ExtractedRole
    requirements: list[dict]
    # research
    company_name: str
    documents: list[dict]
    pages_used: list[str]
    hiring_page_url: str | None
    discussion_sources: list[str]
    discussion_summary: str
    tool_log: list[dict]
    # build_index
    index: IndexResult
    # generation
    brief: Any
    brief_sources: list[str]
    hiring_context: str
    questions: list[dict]
    coverage_passes: int
    gap_fill_stalled: bool
    uncovered: list[str]
    flashcards: list[dict]
    # assemble
    kit: dict
    research: dict


Node = Callable[[KitState], Awaitable[dict]]


def traced(name: str, fn: Node) -> Node:
    """Records each node's duration (plus any `_trace` details it returns) in state.trace."""

    async def node(state: KitState) -> dict:
        started = time.perf_counter()
        update = await fn(state)
        entry = {"node": name, "ms": round((time.perf_counter() - started) * 1000), **update.pop("_trace", {})}
        update["trace"] = [entry]
        return update

    node.__name__ = name
    return node


# ---- nodes ----


async def extract_requirements_node(state: KitState) -> dict:
    warnings = []
    if len(state["jd"].strip()) < 10:
        warnings.append("Job description is extremely short; extraction will be thin, not fabricated.")
    extracted = await extract_requirements(state["jd"])
    requirements = [
        {"id": f"r{i + 1}", "text": r.text, "kind": r.kind, "priority": r.priority}
        for i, r in enumerate(extracted.requirements)
    ]
    return {"extracted": extracted, "requirements": requirements, "warnings": warnings, "_trace": {"requirements": len(requirements)}}


async def research_node(state: KitState) -> dict:
    url = state["company_url"]
    company_name = derive_company_name(url)
    check = await validate_external_url(url, allow_private_networks=state["allow_private_networks"])
    warnings = [] if check.ok else [f"Company URL could not be used: {check.reason}"]

    outcome = await run_research(
        company_name,
        url,
        llm=chat_model(),
        crawl_allowed=check.ok,
        allow_private_networks=state["allow_private_networks"],
    )
    return {
        "company_name": company_name,
        "documents": outcome.documents,
        "pages_used": outcome.pages_used,
        "hiring_page_url": outcome.hiring_page_url,
        "discussion_sources": outcome.discussion_sources,
        "discussion_summary": outcome.discussion_summary,
        "tool_log": outcome.tool_log,
        "warnings": warnings + outcome.warnings,
        "_trace": {
            "transport": outcome.transport,
            "documents": len(outcome.documents),
            "tool_calls": [f"{t['tool']}({t['by']}, {t['status']})" for t in outcome.tool_log],
        },
    }


async def build_index_node(state: KitState) -> dict:
    documents = state.get("documents", [])
    warnings = []
    try:
        index = await build_index(documents)
    except EmbeddingError as err:
        log.warning("Embedding provider failed, falling back to lexical embeddings: %s", err)
        warnings.append("Embedding provider was unavailable; retrieval used lexical matching instead.")
        index = await build_index(documents, HashingEmbeddings())
    if index.chunks == 0:
        warnings.append("No research material was indexed; the kit relies on the job description alone.")
    return {
        "index": index,
        "warnings": warnings,
        "_trace": {"embedding_model": index.embedding_model, "sources": index.sources, "chunks": index.chunks, "dropped_chunks": index.dropped_chunks},
    }


async def write_brief_node(state: KitState) -> dict:
    passages, sources = await brief_passages(state["index"].store, state["company_name"])
    brief = await generate_company_brief(state["company_name"], passages)
    return {"brief": brief, "brief_sources": sources, "_trace": {"sources_used": len(sources), "sources": sources[:5]}}


async def generate_questions_node(state: KitState) -> dict:
    store, company = state["index"].store, state["company_name"]
    title = state["extracted"].title
    requirements = state["requirements"]

    questions = await questions_for_kinds(requirements, title, company, store)

    # Add system-design questions only when the company's own material says
    # its process includes that round.
    hiring_context = await hiring_process_context(store, company)
    system_design = bool(SYSTEM_DESIGN.search(hiring_context))
    if system_design:
        technical_musts = [r for r in requirements if r["kind"] == "technical" and r["priority"] == "must"]
        context = await category_context(store, company, title, "system-design", technical_musts)
        items = await generate_questions_for_requirements(technical_musts, "system-design", title, context)
        questions += to_questions(items, "system-design", technical_musts, len(questions))

    return {
        "questions": questions,
        "hiring_context": hiring_context,
        "coverage_passes": 1,
        "gap_fill_stalled": False,
        "_trace": {"questions": len(questions), "system_design_round_found": system_design},
    }


async def check_coverage_node(state: KitState) -> dict:
    uncovered = find_uncovered_requirements(state["requirements"], state["questions"])
    return {"uncovered": uncovered, "_trace": {"pass": state["coverage_passes"], "uncovered": uncovered}}


def route_after_coverage(state: KitState) -> str:
    if state["uncovered"] and state["coverage_passes"] <= MAX_COVERAGE_PASSES and not state.get("gap_fill_stalled"):
        return "close_gaps"
    return "coverage_done"


async def close_gaps_node(state: KitState) -> dict:
    gaps = set(state["uncovered"])
    gap_requirements = [r for r in state["requirements"] if r["id"] in gaps]
    extra = await questions_for_kinds(gap_requirements, state["extracted"].title, state["company_name"], state["index"].store)
    questions = state["questions"] + renumber(extra, len(state["questions"]))
    return {
        "questions": questions,
        "coverage_passes": state["coverage_passes"] + 1,
        "gap_fill_stalled": not extra,  # the model produced nothing new: stop rather than loop
        "_trace": {"targeted": sorted(gaps), "added": len(extra)},
    }


async def coverage_done_node(state: KitState) -> dict:
    return {"_trace": {"passes": state["coverage_passes"], "uncovered": state["uncovered"]}}


async def generate_flashcards_node(state: KitState) -> dict:
    known = {r["id"] for r in state["requirements"]}
    cards = await generate_flashcards(state["requirements"])
    flashcards = [
        {"id": f"f{i + 1}", "front": c.front, "back": c.back, "requirement_ids": [rid for rid in c.requirement_ids if rid in known]}
        for i, c in enumerate(cards)
    ]
    return {"flashcards": flashcards, "_trace": {"flashcards": len(flashcards)}}


async def assemble_node(state: KitState) -> dict:
    extracted, brief, requirements, questions = state["extracted"], state["brief"], state["requirements"], state["questions"]
    warnings = []
    uncovered = find_uncovered_requirements(requirements, questions)
    if uncovered:
        must = find_uncovered_must_haves(requirements, questions)
        suffix = f" ({len(must)} are must-have)." if must else "."
        warnings.append(f"{len(uncovered)} requirement(s) remain uncovered after {state['coverage_passes']} pass(es){suffix}")

    pages = state.get("pages_used", [])
    kit = {
        "source": {
            "company": state["company_name"],
            "company_url": state["company_url"],
            "role": extracted.title,
            "location": "",
            "jd_chars": len(state["jd"]),
            "researched_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "pages_used": pages,
        },
        "company_brief": {
            "summary": brief.summary,
            "what_they_do": brief.what_they_do,
            "sources": [s for s in dict.fromkeys([*state.get("brief_sources", []), *pages, *state.get("discussion_sources", [])]) if s.startswith("http")][:20],
        },
        "role": {
            "title": extracted.title,
            "seniority": extracted.seniority,
            "responsibilities": extracted.responsibilities,
            "requirements": requirements,
        },
        "questions": questions,
        "flashcards": state["flashcards"],
        "schedule": build_schedule(requirements, questions, state["days"]),
        "coverage": {"uncovered_requirement_ids": uncovered, "passes": state["coverage_passes"]},
    }

    valid, errors = validate_kit(kit)
    if not valid:
        raise KitValidationError(f"Generated kit failed structural validation: {'; '.join(errors)}")

    docs = state.get("documents", [])
    about = next((d["text"] for d in docs if d["kind"] == "company_page"), "")
    hiring = next((d["text"] for d in docs if d["kind"] == "hiring_page"), None)
    index = state["index"]
    research = {
        "pagesUsed": pages,
        "hiringPageUrl": state.get("hiring_page_url"),
        "discussionSummary": state.get("discussion_summary", ""),
        "discussionSources": state.get("discussion_sources", []),
        # Raw text kept only as a fallback if the vector index is ever missing.
        "aboutText": about[:6000],
        "hiringText": hiring[:6000] if hiring else None,
        "index": {"embeddingModel": index.embedding_model, "sources": index.sources, "chunks": index.chunks, "droppedChunks": index.dropped_chunks},
        "toolCalls": state.get("tool_log", []),
    }
    return {"kit": kit, "research": research, "warnings": warnings}


# ---- graph ----


def build_kit_graph():
    g = StateGraph(KitState)
    nodes = {
        "extract_requirements": extract_requirements_node,
        "research": research_node,
        "build_index": build_index_node,
        "write_brief": write_brief_node,
        "generate_questions": generate_questions_node,
        "check_coverage": check_coverage_node,
        "close_gaps": close_gaps_node,
        "coverage_done": coverage_done_node,
        "generate_flashcards": generate_flashcards_node,
        "assemble": assemble_node,
    }
    for name, fn in nodes.items():
        g.add_node(name, traced(name, fn))

    g.add_edge(START, "extract_requirements")
    g.add_edge(START, "research")
    g.add_edge("research", "build_index")
    g.add_edge("build_index", "write_brief")
    g.add_edge(["extract_requirements", "build_index"], "generate_questions")
    g.add_edge("extract_requirements", "generate_flashcards")
    g.add_edge("generate_questions", "check_coverage")
    g.add_conditional_edges("check_coverage", route_after_coverage, {"close_gaps": "close_gaps", "coverage_done": "coverage_done"})
    g.add_edge("close_gaps", "check_coverage")
    g.add_edge(["write_brief", "generate_flashcards", "coverage_done"], "assemble")
    g.add_edge("assemble", END)
    return g.compile()


KIT_GRAPH = build_kit_graph()


async def generate_kit(jd: str, company_url: str, days: int, *, allow_private_networks: bool = False) -> dict:
    """Runs the graph. Returns {"kit", "warnings", "research", "index", "trace"}."""
    final = await KIT_GRAPH.ainvoke(
        {"jd": jd, "company_url": company_url, "days": days, "allow_private_networks": allow_private_networks, "warnings": [], "trace": []},
        {"recursion_limit": 40, "run_name": "interview_kit_graph"},
    )
    research = {**final["research"], "trace": final["trace"]}
    return {"kit": final["kit"], "warnings": final["warnings"], "research": research, "index": final["index"], "trace": final["trace"]}


# ---- helpers ----


async def questions_for_kinds(requirements: list[dict], role_title: str, company: str, store) -> list[dict]:
    """One category-specific call per requirement kind, each with its own retrieved context."""
    by_kind: dict[str, list[dict]] = {}
    for r in requirements:
        by_kind.setdefault(r["kind"], []).append(r)

    questions: list[dict] = []
    for kind, reqs in by_kind.items():
        category = KIND_TO_CATEGORY[kind]
        context = await category_context(store, company, role_title, category, reqs)
        items = await generate_questions_for_requirements(reqs, category, role_title, context)
        questions += to_questions(items, category, reqs, len(questions))
    return questions


def to_questions(items: list[GeneratedQuestion], category: str, scope: list[dict], start: int) -> list[dict]:
    scope_ids = {r["id"] for r in scope}
    return [
        {
            "id": f"q{start + i + 1}",
            "requirement_ids": [rid for rid in item.requirement_ids if rid in scope_ids],
            "category": category,
            "prompt": item.prompt,
            "answer_outline": item.answer_outline,
            "difficulty": item.difficulty,
        }
        for i, item in enumerate(items)
    ]


def renumber(questions: list[dict], start: int) -> list[dict]:
    return [{**q, "id": f"q{start + i + 1}"} for i, q in enumerate(questions)]


def derive_company_name(company_url: str) -> str:
    try:
        host = urlparse(company_url).hostname or ""
    except ValueError:
        return ""
    label = host.removeprefix("www.").split(".")[0] if host else ""
    return label[:1].upper() + label[1:]
