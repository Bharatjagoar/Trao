"""Retrieval queries used by the graph and by single-section regeneration, so
both build prompts from the index the same way."""

from app.rag.indexer import format_passages, retrieve, sources_of
from app.rag.store import KitVectorStore

HIRING_KINDS = ["hiring_page", "discussion", "search_answer"]


async def brief_passages(store: KitVectorStore, company: str) -> tuple[str, list[str]]:
    hits = await retrieve(
        store,
        [
            f"What does {company} do? Products, services, customers and mission.",
            f"About {company}: history, team, culture and values.",
            f"{company} hiring process and interview rounds.",
        ],
        k=4,
    )
    return format_passages(hits, max_chars=6000), sources_of(hits)


async def hiring_process_context(store: KitVectorStore, company: str) -> str:
    hits = await retrieve(
        store,
        [f"{company} interview process: stages, rounds, take-home, coding test, system design interview"],
        k=4,
        kinds=HIRING_KINDS,
    )
    return format_passages(hits, max_chars=3000)


async def category_context(store: KitVectorStore, company: str, role: str, category: str, requirements: list[dict]) -> str:
    """Passages relevant to this batch of requirements, plus how the company
    interviews, within one character budget."""
    topic = "; ".join(r["text"] for r in requirements)[:600]
    hits = await retrieve(store, [f"{company} {role}: {topic}"], k=4)
    hits += await retrieve(store, [f"{company} {category} interview questions and process"], k=3, kinds=HIRING_KINDS)
    unique = {doc.id: (doc, score) for doc, score in hits}
    ranked = sorted(unique.values(), key=lambda pair: pair[1], reverse=True)
    return format_passages(ranked, max_chars=4500)


def legacy_passages(research: dict | None) -> str:
    """For kits created before retrieval indexing: fall back to the raw
    research text that was cached on the kit."""
    research = research or {}
    parts = [
        ("company_page", research.get("aboutText")),
        ("hiring_page", research.get("hiringText")),
        ("public_discussion", research.get("discussionSummary")),
    ]
    return "\n\n".join(f"[{label}]\n{text[:3000]}" for label, text in parts if text)
