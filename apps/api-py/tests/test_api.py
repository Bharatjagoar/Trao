"""End-to-end tests for every HTTP route, against a real MongoDB.

The LLM pipeline is replaced with a deterministic fake so these run offline
and fast. Set TEST_MONGODB_URI (a database that can be dropped) to run them."""

import os
import time
import uuid

import pytest
from bson import ObjectId

pytestmark = pytest.mark.skipif(not os.getenv("TEST_MONGODB_URI"), reason="TEST_MONGODB_URI not set")

from fastapi.testclient import TestClient  # noqa: E402

from app.llm.prompts.company_brief import Brief  # noqa: E402
from app.llm.prompts.generate_questions import GeneratedQuestion  # noqa: E402
from app.main import create_app  # noqa: E402
from app.rag.embeddings import HashingEmbeddings  # noqa: E402
from app.rag.indexer import build_index  # noqa: E402
from app.routes import kits as kits_routes  # noqa: E402
from app.routes.kits import make_dedupe_key  # noqa: E402
from app.scheduling.scheduler import build_schedule  # noqa: E402

REQUIREMENTS = [
    {"id": "r1", "text": "Python", "kind": "technical", "priority": "must"},
    {"id": "r2", "text": "Communication", "kind": "behavioural", "priority": "must"},
    {"id": "r3", "text": "Fintech", "kind": "domain", "priority": "nice"},
]


async def fake_generate_kit(jd, company_url, days, *, allow_private_networks=False):
    if "FAIL" in jd:
        raise RuntimeError("simulated provider outage")
    questions = [
        {"id": "q1", "requirement_ids": ["r1"], "category": "technical", "prompt": "Explain asyncio.", "answer_outline": "Event loop.", "difficulty": 3},
        {"id": "q2", "requirement_ids": ["r1"], "category": "technical", "prompt": "GIL?", "answer_outline": "Lock.", "difficulty": 2},
        {"id": "q3", "requirement_ids": ["r2"], "category": "behavioural", "prompt": "Tell me about a conflict.", "answer_outline": "STAR.", "difficulty": 1},
        {"id": "q4", "requirement_ids": ["r3"], "category": "company-fit", "prompt": "Why fintech?", "answer_outline": "Domain.", "difficulty": 1},
    ]
    kit = {
        "source": {"company": "Acme", "company_url": company_url, "role": "Backend Engineer", "location": "", "jd_chars": len(jd), "researched_at": "2026-01-01T00:00:00.000Z", "pages_used": [company_url]},
        "company_brief": {"summary": "Acme builds things.", "what_they_do": "Payments.", "sources": [company_url]},
        "role": {"title": "Backend Engineer", "seniority": "Mid", "responsibilities": ["Build APIs"], "requirements": REQUIREMENTS},
        "questions": questions,
        "flashcards": [
            {"id": "f1", "front": "asyncio?", "back": "Event loop.", "requirement_ids": ["r1"]},
            {"id": "f2", "front": "STAR?", "back": "Situation...", "requirement_ids": ["r2"]},
            {"id": "f3", "front": "Fintech?", "back": "Money.", "requirement_ids": ["r3"]},
        ],
        "schedule": build_schedule(REQUIREMENTS, questions, days),
        "coverage": {"uncovered_requirement_ids": [], "passes": 1},
    }
    docs = [
        {"source": company_url, "title": "Acme", "kind": "company_page", "text": "Acme builds payment infrastructure for small businesses across India."},
        {"source": f"{company_url}/careers", "title": "Careers", "kind": "hiring_page", "text": "Our interview process has a take-home exercise followed by a system design round."},
    ]
    index = await build_index(docs, HashingEmbeddings())
    trace = [{"node": "research", "ms": 5, "tool_calls": ["crawl_company_site(agent, ok)"]}, {"node": "assemble", "ms": 1}]
    research = {
        "aboutText": "about", "hiringText": "hiring", "pagesUsed": [company_url], "discussionSummary": "", "discussionSources": [],
        "index": {"embeddingModel": index.embedding_model, "sources": 2, "chunks": index.chunks, "droppedChunks": 0},
        "toolCalls": [{"tool": "crawl_company_site", "args": {"url": company_url}, "status": "ok", "by": "agent", "note": "Crawled 2 page(s)"}],
        "trace": trace,
    }
    return {"kit": kit, "warnings": ["No public discussion of this company's interview process was found."], "research": research, "index": index, "trace": trace}


async def fake_brief(company_name, research, store):
    return Brief(summary=f"Fresh summary for {company_name}", what_they_do="Fresh what-they-do")


async def fake_category(requirements, category, role_title, company, research, store):
    return [
        GeneratedQuestion(prompt=f"New {category} question about {r['text']}", answer_outline="Outline", difficulty=2, requirement_ids=[r["id"]])
        for r in requirements
    ]


@pytest.fixture(scope="module")
def client():
    mp = pytest.MonkeyPatch()
    mp.setattr(kits_routes, "generate_kit", fake_generate_kit)
    mp.setattr(kits_routes, "regenerate_company_brief", fake_brief)
    mp.setattr(kits_routes, "regenerate_question_category", fake_category)
    app = create_app()
    with TestClient(app) as c:
        yield c
        # Drop the throwaway database once the module is done.
        from app.db import get_db

        db = get_db()
        c.portal.call(db.client.drop_database, db.name)
    mp.undo()


def register(client, email=None, password="correct-horse"):
    email = email or f"user-{uuid.uuid4().hex[:8]}@example.com"
    res = client.post("/api/auth/register", json={"email": email, "password": password})
    assert res.status_code == 201, res.text
    return email


def wait_ready(client, kit_id, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        doc = client.get(f"/api/kits/{kit_id}").json()
        if doc["status"] in ("ready", "failed"):
            return doc
        time.sleep(0.05)
    raise AssertionError("kit never finished")


def make_kit(client, jd="Backend engineer, Python required", days=3):
    res = client.post("/api/kits", json={"jd": jd, "companyUrl": "https://acme.example", "days": days})
    assert res.status_code == 202, res.text
    return wait_ready(client, res.json()["id"])


# ---- health and docs ----


def test_health(client):
    assert client.get("/health").json() == {"ok": True}


def test_openapi_and_swagger_ui(client):
    spec = client.get("/api/docs.json").json()
    assert spec["openapi"].startswith("3.")
    assert "/api/kits/{kit_id}/regenerate" in spec["paths"]
    for path in ("/api/docs", "/api/docs/"):
        res = client.get(path)
        assert res.status_code == 200 and "swagger-ui" in res.text


def test_unknown_route_uses_error_envelope(client):
    res = client.get("/api/nope")
    assert res.status_code == 404
    assert res.json() == {"error": {"code": "NOT_FOUND", "message": "Route not found."}}


# ---- auth ----


def test_register_login_me_logout(client):
    client.cookies.clear()
    email = register(client, email="Mixed.Case@Example.com")
    assert email.lower() == client.get("/api/auth/me").json()["user"]["email"]

    client.cookies.clear()
    assert client.get("/api/auth/me").status_code == 401

    res = client.post("/api/auth/login", json={"email": "mixed.case@example.com", "password": "correct-horse"})
    assert res.status_code == 200
    assert "httponly" in res.headers["set-cookie"].lower()
    assert client.get("/api/auth/me").status_code == 200

    assert client.post("/api/auth/logout").status_code == 204
    client.cookies.clear()
    assert client.get("/api/auth/me").json()["error"]["code"] == "UNAUTHENTICATED"


def test_register_validation_and_duplicates(client):
    client.cookies.clear()
    res = client.post("/api/auth/register", json={"email": "not-an-email", "password": "longenough"})
    assert res.status_code == 400 and res.json()["error"]["code"] == "VALIDATION_ERROR"

    res = client.post("/api/auth/register", json={"email": "short@example.com", "password": "short"})
    assert res.json()["error"]["message"] == "Password must be at least 8 characters"

    email = register(client)
    res = client.post("/api/auth/register", json={"email": email, "password": "correct-horse"})
    assert res.status_code == 409 and res.json()["error"]["code"] == "EMAIL_TAKEN"


def test_login_rejects_bad_credentials(client):
    email = register(client)
    client.cookies.clear()
    res = client.post("/api/auth/login", json={"email": email, "password": "wrong-password"})
    assert res.status_code == 401 and res.json()["error"]["code"] == "INVALID_CREDENTIALS"
    res = client.post("/api/auth/login", json={"email": "x"})
    assert res.status_code == 400 and res.json()["error"]["code"] == "INVALID_CREDENTIALS"


def test_tampered_session_is_rejected(client):
    client.cookies.clear()
    client.cookies.set("session", "not.a.jwt")
    res = client.get("/api/auth/me")
    assert res.status_code == 401 and res.json()["error"]["code"] == "SESSION_EXPIRED"
    client.cookies.clear()


def test_kits_require_auth(client):
    client.cookies.clear()
    assert client.get("/api/kits").status_code == 401
    assert client.post("/api/kits", json={}).status_code == 401


# ---- kits ----


def test_create_list_get_delete_kit(client):
    client.cookies.clear()
    register(client)
    doc = make_kit(client)
    assert doc["status"] == "ready"
    assert doc["kit"]["role"]["title"] == "Backend Engineer"
    assert doc["meta"]["questions"]["q1"] == "generated"
    assert doc["warnings"]

    listed = client.get("/api/kits").json()["kits"]
    assert listed[0]["id"] == doc["id"]
    assert listed[0]["title"] == "Backend Engineer @ Acme"
    assert listed[0]["createdAt"].endswith("Z")

    assert client.delete(f"/api/kits/{doc['id']}").status_code == 204
    assert client.get(f"/api/kits/{doc['id']}").status_code == 404
    assert client.post(f"/api/kits/{doc['id']}/search", json={"query": "x"}).status_code == 404


def test_duplicate_submission_returns_existing_kit(client):
    client.cookies.clear()
    register(client)
    first = make_kit(client, jd="Duplicate me please")
    res = client.post("/api/kits", json={"jd": "Duplicate me please", "companyUrl": "https://acme.example", "days": 3})
    assert res.status_code == 200
    assert res.json() == {"id": first["id"], "status": "ready", "duplicate": True}


def test_create_kit_validation(client):
    client.cookies.clear()
    register(client)
    cases = [
        ({"jd": "", "companyUrl": "https://a.example", "days": 3}, "Job description is required"),
        ({"jd": "x", "companyUrl": "nope", "days": 3}, "A valid company URL is required"),
        ({"jd": "x", "companyUrl": "https://a.example", "days": 0}, None),
        ({"jd": "x", "companyUrl": "https://a.example", "days": 91}, None),
        ({"jd": "x", "companyUrl": "https://a.example", "days": "3"}, None),
    ]
    for body, message in cases:
        res = client.post("/api/kits", json=body)
        assert res.status_code == 400, body
        if message:
            assert res.json()["error"]["message"] == message


def test_failed_generation_is_reported(client):
    client.cookies.clear()
    register(client)
    res = client.post("/api/kits", json={"jd": "FAIL please", "companyUrl": "https://acme.example", "days": 2})
    doc = wait_ready(client, res.json()["id"])
    assert doc["status"] == "failed"
    assert doc["error"] == {"code": "GENERATION_FAILED", "message": "simulated provider outage"}


def test_batch_creation(client):
    client.cookies.clear()
    register(client)
    cases = [{"jd": f"Role {i}", "companyUrl": "https://acme.example", "days": 2} for i in range(3)]
    res = client.post("/api/kits/batch", json={"cases": cases})
    assert res.status_code == 202
    created = res.json()["kits"]
    assert len(created) == 3 and all(k["status"] == "pending" for k in created)
    for k in created:
        assert wait_ready(client, k["id"])["status"] == "ready"
    assert client.post("/api/kits/batch", json={"cases": []}).status_code == 400


def test_other_users_cannot_see_a_kit(client):
    client.cookies.clear()
    register(client)
    doc = make_kit(client, jd="Private kit")
    client.cookies.clear()
    register(client)
    assert client.get(f"/api/kits/{doc['id']}").status_code == 404
    assert client.delete(f"/api/kits/{doc['id']}").status_code == 404
    assert client.patch(f"/api/kits/{doc['id']}/brief", json={"summary": "hi"}).status_code == 404


def test_malformed_kit_id_is_a_404(client):
    client.cookies.clear()
    register(client)
    assert client.get("/api/kits/not-an-object-id").status_code == 404
    assert client.get(f"/api/kits/{ObjectId()}").status_code == 404


# ---- builder ----


@pytest.fixture
def ready_kit(client):
    client.cookies.clear()
    register(client)
    return make_kit(client, jd=f"Builder kit {uuid.uuid4()}")


def test_edit_brief(client, ready_kit):
    res = client.patch(f"/api/kits/{ready_kit['id']}/brief", json={"summary": "Edited summary"})
    body = res.json()
    assert res.status_code == 200
    assert body["kit"]["company_brief"]["summary"] == "Edited summary"
    assert body["kit"]["company_brief"]["what_they_do"] == "Payments."
    assert body["meta"]["company_brief"]["state"] == "edited"


def test_add_edit_pin_delete_question(client, ready_kit):
    kid = ready_kit["id"]
    res = client.post(f"/api/kits/{kid}/questions", json={"category": "technical", "prompt": "Hand-written", "difficulty": 2, "requirement_ids": ["r1", "bogus"]})
    assert res.status_code == 201
    added = res.json()["kit"]["questions"][-1]
    assert added["id"].startswith("q_manual_") and added["requirement_ids"] == ["r1"]
    assert res.json()["meta"]["questions"][added["id"]] == "pinned"

    res = client.patch(f"/api/kits/{kid}/questions/q2", json={"prompt": "Edited GIL", "difficulty": 3})
    q2 = next(q for q in res.json()["kit"]["questions"] if q["id"] == "q2")
    assert q2["prompt"] == "Edited GIL" and q2["difficulty"] == 3
    assert res.json()["meta"]["questions"]["q2"] == "edited"

    assert client.patch(f"/api/kits/{kid}/questions/nope", json={"prompt": "x"}).json()["error"]["code"] == "QUESTION_NOT_FOUND"
    assert client.patch(f"/api/kits/{kid}/questions/q2", json={"difficulty": 7}).status_code == 400

    res = client.post(f"/api/kits/{kid}/questions/q1/pin")
    assert res.json()["meta"]["questions"]["q1"] == "pinned"

    res = client.delete(f"/api/kits/{kid}/questions/q3")
    kit = res.json()["kit"]
    assert all(q["id"] != "q3" for q in kit["questions"])
    assert "r2" in kit["coverage"]["uncovered_requirement_ids"]
    assert all("q3" not in d["question_ids"] for d in kit["schedule"]["days"])
    assert "q3" not in res.json()["meta"]["questions"]


def test_reorder_questions(client, ready_kit):
    kid = ready_kit["id"]
    ids = [q["id"] for q in ready_kit["kit"]["questions"]][::-1]
    res = client.put(f"/api/kits/{kid}/questions/order", json={"ids": ids})
    assert [q["id"] for q in res.json()["kit"]["questions"]] == ids
    res = client.put(f"/api/kits/{kid}/questions/order", json={"ids": ids[:-1]})
    assert res.status_code == 400
    res = client.put(f"/api/kits/{kid}/questions/order", json={"ids": [ids[0]] * len(ids)})
    assert res.status_code == 400


def test_flashcards_crud(client, ready_kit):
    kid = ready_kit["id"]
    res = client.post(f"/api/kits/{kid}/flashcards", json={"front": "Front", "back": "Back", "requirement_ids": ["r2"]})
    assert res.status_code == 201
    card = res.json()["kit"]["flashcards"][-1]
    assert res.json()["meta"]["flashcards"][card["id"]] == "pinned"

    res = client.patch(f"/api/kits/{kid}/flashcards/f1", json={"back": "New back"})
    assert next(f for f in res.json()["kit"]["flashcards"] if f["id"] == "f1")["back"] == "New back"
    assert res.json()["meta"]["flashcards"]["f1"] == "edited"
    assert client.patch(f"/api/kits/{kid}/flashcards/nope", json={"back": "x"}).status_code == 404
    assert client.post(f"/api/kits/{kid}/flashcards", json={"front": "", "back": "x"}).status_code == 400

    res = client.delete(f"/api/kits/{kid}/flashcards/f2")
    assert all(f["id"] != "f2" for f in res.json()["kit"]["flashcards"])


# ---- regenerate ----


def test_regenerate_brief_and_schedule(client, ready_kit):
    kid = ready_kit["id"]
    res = client.post(f"/api/kits/{kid}/regenerate", json={"section": "company_brief"})
    assert res.status_code == 200
    assert res.json()["kit"]["company_brief"]["summary"] == "Fresh summary for Acme"

    res = client.post(f"/api/kits/{kid}/regenerate", json={"section": "schedule"})
    assert res.status_code == 200
    assert len(res.json()["kit"]["schedule"]["days"]) == 3

    assert client.post(f"/api/kits/{kid}/regenerate", json={"section": "everything"}).status_code == 400


def test_regenerate_category_keeps_protected_questions(client, ready_kit):
    kid = ready_kit["id"]
    client.patch(f"/api/kits/{kid}/questions/q1", json={"prompt": "Keep me"})
    res = client.post(f"/api/kits/{kid}/regenerate", json={"section": "technical"})
    assert res.status_code == 200
    kit, meta = res.json()["kit"], res.json()["meta"]
    technical = [q for q in kit["questions"] if q["category"] == "technical"]
    assert any(q["id"] == "q1" and q["prompt"] == "Keep me" for q in technical)
    assert all(q["id"] != "q2" for q in kit["questions"])
    new = [q for q in technical if q["id"] != "q1"]
    assert new and all(meta["questions"][q["id"]] == "generated" for q in new)
    scheduled = {qid for d in kit["schedule"]["days"] for qid in d["question_ids"]}
    assert scheduled == {q["id"] for q in kit["questions"]}


# ---- practice ----


def test_practice_flow(client, ready_kit):
    kid = ready_kit["id"]
    nxt = client.get(f"/api/kits/{kid}/practice/next").json()
    assert nxt == {"order": ["f1", "f2", "f3"], "covered": 0, "total": 3}

    res = client.post(f"/api/kits/{kid}/practice/f1", json={"confidence": 5})
    assert res.json()["practice"]["f1"]["confidence"] == 5
    client.post(f"/api/kits/{kid}/practice/f2", json={"confidence": 2})

    nxt = client.get(f"/api/kits/{kid}/practice/next").json()
    assert nxt["order"] == ["f3", "f2", "f1"] and nxt["covered"] == 2
    assert client.post(f"/api/kits/{kid}/practice/f1", json={"confidence": 9}).status_code == 400


# ---- compatibility with documents written by the previous backend ----


def test_dedupe_key_matches_previous_implementation():
    jd = "  Senior Backend Engineer — Python, Kafka 🚀\nMust have 5+ years "
    key = make_dedupe_key(ObjectId("6aa17edf307e840d304ba884"), jd, "HTTPS://Acme.example/ ")
    assert key == "6aa17edf307e840d304ba884:-1443911999"
    assert make_dedupe_key("u", "", "") == "u:1856"


# ---- retrieval routes ----


def test_search_returns_ranked_chunks(client, ready_kit):
    res = client.post(f"/api/kits/{ready_kit['id']}/search", json={"query": "interview process system design round", "k": 2})
    assert res.status_code == 200
    body = res.json()
    assert body["embeddingModel"].startswith("hashing:")
    assert body["results"][0]["kind"] == "hiring_page"
    assert body["results"][0]["score"] >= body["results"][-1]["score"]

    res = client.post(f"/api/kits/{ready_kit['id']}/search", json={"query": "payments", "kind": "company_page"})
    assert all(r["kind"] == "company_page" for r in res.json()["results"])
    assert client.post(f"/api/kits/{ready_kit['id']}/search", json={"query": ""}).status_code == 400


def test_trace_route(client, ready_kit):
    body = client.get(f"/api/kits/{ready_kit['id']}/trace").json()
    assert [n["node"] for n in body["nodes"]] == ["research", "assemble"]
    assert body["toolCalls"][0]["tool"] == "crawl_company_site"
    assert body["index"]["chunks"] >= 2


def test_search_on_a_kit_without_index(client):
    client.cookies.clear()
    register(client)
    doc = make_kit(client, jd="FAIL for search")
    res = client.post(f"/api/kits/{doc['id']}/search", json={"query": "anything"})
    assert res.status_code == 404 and res.json()["error"]["code"] == "NO_INDEX"
    assert client.get(f"/api/kits/{doc['id']}/trace").json()["error"]["code"] == "NO_TRACE"


def test_interrupted_generations_are_failed_on_startup(client):
    from app.db import get_db
    from app.main import fail_interrupted_generations

    client.cookies.clear()
    register(client)
    user_id = client.get("/api/auth/me").json()["user"]["id"]
    inserted = client.portal.call(get_db().kits.insert_one, {"userId": ObjectId(user_id), "status": "generating", "input": {"jd": "x", "companyUrl": "https://a.example", "days": 1}, "warnings": []})
    client.portal.call(fail_interrupted_generations)
    doc = client.get(f"/api/kits/{inserted.inserted_id}").json()
    assert doc["status"] == "failed" and doc["error"]["code"] == "GENERATION_INTERRUPTED"
