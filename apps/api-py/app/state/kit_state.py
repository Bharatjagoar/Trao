"""Generated / edited / pinned state per kit item.

Stored next to the kit (never inside it) so the kit itself always matches the
schema. Questions and flashcards are tracked per item: an "edited" or "pinned"
item survives when its category is regenerated, while untouched "generated"
items in that category are replaced. The company brief and schedule are single
blobs and are regenerated wholesale."""

import copy

PROTECTED_STATES = ("edited", "pinned")


def initial_meta(question_ids: list[str], flashcard_ids: list[str]) -> dict:
    return {
        "company_brief": {"state": "generated"},
        "schedule": {"state": "generated"},
        "questions": {qid: "generated" for qid in question_ids},
        "flashcards": {fid: "generated" for fid in flashcard_ids},
    }


def mark_edited(meta: dict, section: str, item_id: str) -> dict:
    updated = copy.deepcopy(meta)
    current = updated[section].get(item_id)
    updated[section][item_id] = "pinned" if current == "pinned" else "edited"
    return updated


def mark_pinned(meta: dict, section: str, item_id: str) -> dict:
    updated = copy.deepcopy(meta)
    updated[section][item_id] = "pinned"
    return updated


def is_protected(meta: dict, section: str, item_id: str) -> bool:
    return meta[section].get(item_id) in PROTECTED_STATES
