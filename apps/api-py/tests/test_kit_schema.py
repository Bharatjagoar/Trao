from app.schema.kit_schema import validate_kit


def base_kit():
    return {
        "source": {
            "company": "Acme",
            "company_url": "https://acme.example",
            "role": "Backend Engineer",
            "location": "",
            "jd_chars": 500,
            "researched_at": "2026-01-01T00:00:00.000Z",
            "pages_used": ["https://acme.example"],
        },
        "company_brief": {"summary": "A company.", "what_they_do": "Makes things.", "sources": []},
        "role": {
            "title": "Backend Engineer",
            "seniority": "Senior",
            "responsibilities": ["Ship features"],
            "requirements": [{"id": "r1", "text": "5+ years with Python", "kind": "technical", "priority": "must"}],
        },
        "questions": [
            {
                "id": "q1",
                "requirement_ids": ["r1"],
                "category": "technical",
                "prompt": "Explain the GIL.",
                "answer_outline": "Discuss threads vs processes.",
                "difficulty": 2,
            }
        ],
        "flashcards": [{"id": "f1", "front": "What is the GIL?", "back": "A global interpreter lock.", "requirement_ids": ["r1"]}],
        "schedule": {"days_available": 1, "days": [{"day": 1, "focus": "technical", "question_ids": ["q1"], "minutes": 30}]},
        "coverage": {"uncovered_requirement_ids": [], "passes": 1},
    }


def test_accepts_a_well_formed_kit():
    assert validate_kit(base_kit()) == (True, [])


def test_rejects_schedule_reference_to_missing_question():
    kit = base_kit()
    kit["schedule"]["days"][0]["question_ids"].append("q_missing")
    valid, errors = validate_kit(kit)
    assert not valid
    assert any("q_missing" in e for e in errors)


def test_rejects_question_reference_to_unknown_requirement():
    kit = base_kit()
    kit["questions"][0]["requirement_ids"].append("r_missing")
    assert not validate_kit(kit)[0]


def test_rejects_duplicate_requirement_ids():
    kit = base_kit()
    kit["role"]["requirements"].append(dict(kit["role"]["requirements"][0]))
    assert not validate_kit(kit)[0]


def test_rejects_mismatched_days_available():
    kit = base_kit()
    kit["schedule"]["days_available"] = 3
    assert not validate_kit(kit)[0]


def test_rejects_fractional_difficulty():
    kit = base_kit()
    kit["questions"][0]["difficulty"] = 1.5
    assert not validate_kit(kit)[0]


def test_rejects_unknown_priority():
    kit = base_kit()
    kit["role"]["requirements"][0]["priority"] = "should-have"
    assert not validate_kit(kit)[0]


def test_rejects_missing_section():
    kit = base_kit()
    del kit["coverage"]
    valid, errors = validate_kit(kit)
    assert not valid
    assert any(e.startswith("coverage") for e in errors)
