from app.scheduling.coverage import find_uncovered_must_haves, find_uncovered_requirements


def req(rid, priority="must"):
    return {"id": rid, "text": rid, "kind": "technical", "priority": priority}


def q(qid, requirement_ids):
    return {"id": qid, "requirement_ids": requirement_ids, "category": "technical", "prompt": qid, "answer_outline": "", "difficulty": 1}


def test_returns_requirements_with_no_covering_question():
    assert find_uncovered_requirements([req("r1"), req("r2")], [q("q1", ["r1"])]) == ["r2"]


def test_empty_when_everything_is_covered():
    assert find_uncovered_requirements([req("r1"), req("r2")], [q("q1", ["r1", "r2"])]) == []


def test_requirement_covered_by_several_questions_counts_once():
    assert find_uncovered_requirements([req("r1")], [q("q1", ["r1"]), q("q2", ["r1"])]) == []


def test_must_haves_ignore_nice_to_have_gaps():
    assert find_uncovered_must_haves([req("r1", "must"), req("r2", "nice")], []) == ["r1"]


def test_must_haves_empty_once_every_must_is_covered():
    assert find_uncovered_must_haves([req("r1", "must"), req("r2", "nice")], [q("q1", ["r1"])]) == []
