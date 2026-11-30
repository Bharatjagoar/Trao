import pytest

from app.scheduling.scheduler import build_schedule


def req(rid, priority="must"):
    return {"id": rid, "text": rid, "kind": "technical", "priority": priority}


def q(qid, requirement_ids, difficulty=2):
    return {"id": qid, "requirement_ids": requirement_ids, "category": "technical", "prompt": qid, "answer_outline": "", "difficulty": difficulty}


def test_produces_exactly_the_requested_number_of_days():
    schedule = build_schedule([req("r1"), req("r2")], [q("q1", ["r1"]), q("q2", ["r2"])], 5)
    assert len(schedule["days"]) == 5
    assert schedule["days_available"] == 5


def test_places_every_question_somewhere():
    questions = [q("q1", ["r1"]), q("q2", ["r2"]), q("q3", ["r3"])]
    schedule = build_schedule([req("r1"), req("r2"), req("r3")], questions, 2)
    assert sorted(qid for d in schedule["days"] for qid in d["question_ids"]) == ["q1", "q2", "q3"]


def test_harder_must_have_material_goes_first():
    schedule = build_schedule([req("r1", "must"), req("r2", "nice")], [q("q1", ["r2"], 1), q("q2", ["r1"], 3)], 2)
    assert "q2" in schedule["days"][0]["question_ids"]


def test_minutes_are_integers():
    schedule = build_schedule([req("r1")], [q("q1", ["r1"], 2)], 3)
    assert all(isinstance(d["minutes"], int) for d in schedule["days"])


def test_one_day_schedule_holds_everything():
    schedule = build_schedule([req("r1")], [q("q1", ["r1"])], 1)
    assert len(schedule["days"]) == 1
    assert schedule["days"][0]["question_ids"] == ["q1"]


def test_more_days_than_questions_keeps_every_day():
    schedule = build_schedule([req("r1")], [q("q1", ["r1"])], 10)
    assert len(schedule["days"]) == 10
    assert any(d["question_ids"] for d in schedule["days"])
    assert schedule["days"][-1]["focus"] == "Review and consolidation"


@pytest.mark.parametrize("days", [0, -1, 1.5])
def test_rejects_a_non_positive_or_fractional_day_count(days):
    with pytest.raises(ValueError):
        build_schedule([req("r1")], [q("q1", ["r1"])], days)
