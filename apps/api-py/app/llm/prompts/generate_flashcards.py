from pydantic import BaseModel

from app.llm.client import StructuredChain


class GeneratedCard(BaseModel):
    front: str
    back: str
    requirement_ids: list[str]


class GeneratedCards(BaseModel):
    flashcards: list[GeneratedCard]


SYSTEM = """You turn interview requirements into short recall flashcards: a concise front (a prompt
or question) and a concise back (the key point to remember). Each card should stand alone without
needing the original question for context. requirement_ids must use only the ids given to you.
Respond with JSON only."""

chain = StructuredChain("generate_flashcards", SYSTEM, GeneratedCards, temperature=0.5)


async def generate_flashcards(requirements: list[dict]) -> list[GeneratedCard]:
    if not requirements:
        return []
    req_list = "\n".join(f"- {r['id']}: {r['text']}" for r in requirements)
    prompt = f"Requirements:\n{req_list}\n\nGenerate exactly one flashcard per requirement above."
    result = await chain.ainvoke(prompt)
    return result.flashcards
