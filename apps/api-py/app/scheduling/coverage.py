"""Coverage checking is deterministic: the application decides what counts as
covered, never the model."""


def find_uncovered_requirements(requirements: list[dict], questions: list[dict]) -> list[str]:
    covered = {rid for q in questions for rid in q["requirement_ids"]}
    return [r["id"] for r in requirements if r["id"] not in covered]


def find_uncovered_must_haves(requirements: list[dict], questions: list[dict]) -> list[str]:
    uncovered = set(find_uncovered_requirements(requirements, questions))
    return [r["id"] for r in requirements if r["priority"] == "must" and r["id"] in uncovered]
