"""Single-section regeneration. Prompts are built from the kit's stored
vector index when it has one, and from cached research text otherwise."""

from app.llm.prompts.company_brief import Brief, generate_company_brief
from app.llm.prompts.generate_questions import GeneratedQuestion, generate_questions_for_requirements
from app.pipeline.context import brief_passages, category_context, legacy_passages
from app.rag.store import KitVectorStore
from app.scheduling.scheduler import build_schedule


async def regenerate_company_brief(company_name: str, research: dict | None, store: KitVectorStore | None) -> Brief:
    if store is not None and len(store):
        passages, _sources = await brief_passages(store, company_name)
    else:
        passages = legacy_passages(research)
    return await generate_company_brief(company_name, passages)


def regenerate_schedule(requirements: list[dict], questions: list[dict], days: int) -> dict:
    return build_schedule(requirements, questions, days)


async def regenerate_question_category(
    requirements: list[dict],
    category: str,
    role_title: str,
    company: str,
    research: dict | None,
    store: KitVectorStore | None,
) -> list[GeneratedQuestion]:
    """Regenerates one category's unprotected questions. The caller filters out
    requirements only covered by pinned/edited questions and assigns fresh ids."""
    if store is not None and len(store):
        context = await category_context(store, company, role_title, category, requirements)
    else:
        context = legacy_passages(research)
    return await generate_questions_for_requirements(requirements, category, role_title, context)
