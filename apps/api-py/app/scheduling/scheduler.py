"""Day allocation is plain arithmetic, not a model call. Higher-priority and
harder material is sorted to the front and split into contiguous day chunks,
so day 1 always carries the hardest material."""

import math

DIFFICULTY_MINUTES = {1: 15, 2: 25, 3: 40}
EMPTY_DAY_MINUTES = 20


def _priority_score(q: dict, requirement_by_id: dict[str, dict]) -> int:
    score = q["difficulty"] * 10
    for rid in q["requirement_ids"]:
        if requirement_by_id.get(rid, {}).get("priority") == "must":
            score += 50
    if q["category"] == "system-design":
        score += 5
    return score


def question_minutes(q: dict) -> int:
    return DIFFICULTY_MINUTES.get(q["difficulty"], 20)


def build_schedule(requirements: list[dict], questions: list[dict], days_available: int) -> dict:
    if not isinstance(days_available, int) or isinstance(days_available, bool) or days_available < 1:
        raise ValueError("days_available must be a positive integer")

    requirement_by_id = {r["id"]: r for r in requirements}
    # sorted() is stable, so equal scores keep their original order.
    ordered = sorted(questions, key=lambda q: _priority_score(q, requirement_by_id), reverse=True)

    per_day = math.ceil(len(ordered) / days_available) if ordered else 0
    days = []
    for d in range(days_available):
        chunk = ordered[d * per_day : (d + 1) * per_day]
        categories = list(dict.fromkeys(q["category"] for q in chunk))
        days.append(
            {
                "day": d + 1,
                "focus": " & ".join(categories) if chunk else "Review and consolidation",
                "question_ids": [q["id"] for q in chunk],
                "minutes": sum(question_minutes(q) for q in chunk) if chunk else EMPTY_DAY_MINUTES,
            }
        )

    return {"days_available": days_available, "days": days}
