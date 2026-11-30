import asyncio
import copy
import logging
import time

from bson import ObjectId
from fastapi import APIRouter, Depends, Response

from app.auth.deps import current_user_id
from app.db import get_db, iso, utcnow
from app.errors import ApiError
from app.pipeline.graph import generate_kit
from app.pipeline.regenerate import regenerate_company_brief, regenerate_question_category, regenerate_schedule
from app.rag.indexer import retrieve
from app.rag.persistence import delete_index, load_index, save_index
from app.scheduling.coverage import find_uncovered_requirements
from app.scheduling.scheduler import question_minutes
from app.schema.api_models import (
    BatchCreated,
    BatchInput,
    BriefEdit,
    ErrorResponse,
    FlashcardCreate,
    FlashcardEdit,
    KitCreated,
    KitDocFull,
    KitInput,
    KitList,
    KitWithMeta,
    PracticeAnswer,
    PracticeLog,
    PracticeNext,
    QuestionCreate,
    QuestionEdit,
    RegenerateRequest,
    Reorder,
    SearchRequest,
    SearchResponse,
    TraceResponse,
)
from app.schema.kit_schema import validate_kit
from app.state.kit_state import initial_meta, is_protected, mark_edited, mark_pinned

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/kits", dependencies=[Depends(current_user_id)])

ACTIVE_STATUSES = ["pending", "generating", "ready"]
NOT_FOUND = {404: {"model": ErrorResponse, "description": "Kit not found (or not owned by the caller)"}}
NOT_READY = {404: {"model": ErrorResponse, "description": "Kit not found or not ready"}}

# Background generation tasks; held here so they aren't garbage-collected mid-run.
_running: set[asyncio.Task] = set()


# ---- helpers ----


def make_dedupe_key(user_id: ObjectId, jd: str, company_url: str) -> str:
    """32-bit string hash over UTF-16 code units, identical to the key the
    web app's earlier kits were stored with, so duplicate detection keeps
    working across existing documents."""
    normalized = f"{jd.strip().lower()}::{company_url.strip().lower()}"
    data = normalized.encode("utf-16-le")
    h = 0
    for i in range(0, len(data), 2):
        h = (h * 31 + int.from_bytes(data[i : i + 2], "little")) & 0xFFFFFFFF
    if h >= 0x80000000:
        h -= 0x100000000
    return f"{user_id}:{h}"


def base36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = digits[r] + out
    return out or "0"


def stamp() -> str:
    return base36(int(time.time() * 1000))


async def load_owned(kit_id: str, user_id: ObjectId) -> dict | None:
    if not ObjectId.is_valid(kit_id):
        return None
    return await get_db().kits.find_one({"_id": ObjectId(kit_id), "userId": user_id})


async def load_ready(kit_id: str, user_id: ObjectId) -> tuple[dict, dict, dict]:
    doc = await load_owned(kit_id, user_id)
    if not doc or not doc.get("kit") or not doc.get("meta"):
        raise ApiError(404, "NOT_FOUND", "Kit not found or not ready.")
    return doc, doc["kit"], doc["meta"]


def recompute_coverage(kit: dict) -> None:
    kit["coverage"]["uncovered_requirement_ids"] = find_uncovered_requirements(kit["role"]["requirements"], kit["questions"])


def prune_schedule(kit: dict) -> None:
    by_id = {q["id"]: q for q in kit["questions"]}
    for day in kit["schedule"]["days"]:
        day["question_ids"] = [qid for qid in day["question_ids"] if qid in by_id]
        day["minutes"] = sum(question_minutes(by_id[qid]) for qid in day["question_ids"])


def valid_requirement_ids(kit: dict, ids: list[str]) -> list[str]:
    known = {r["id"] for r in kit["role"]["requirements"]}
    return [rid for rid in ids if rid in known]


async def persist(doc: dict, kit: dict, meta: dict) -> dict:
    valid, errors = validate_kit(kit)
    if not valid:
        raise ApiError(422, "INVALID_KIT", f"Edit produced an invalid kit: {'; '.join(errors)}")
    await get_db().kits.update_one({"_id": doc["_id"]}, {"$set": {"kit": kit, "meta": meta, "updatedAt": utcnow()}})
    return {"kit": kit, "meta": meta}


async def run_generation(kit_id: ObjectId) -> None:
    kits = get_db().kits
    doc = await kits.find_one({"_id": kit_id})
    if not doc:
        return
    await kits.update_one({"_id": kit_id}, {"$set": {"status": "generating", "updatedAt": utcnow()}})

    try:
        result = await generate_kit(doc["input"]["jd"], doc["input"]["companyUrl"], doc["input"]["days"])
        kit = result["kit"]
        index = result["index"]
        await save_index(kit_id, index.store, index.embedding_model)
        update = {
            "$set": {
                "kit": kit,
                "meta": initial_meta([q["id"] for q in kit["questions"]], [f["id"] for f in kit["flashcards"]]),
                "research": result["research"],
                "warnings": result["warnings"],
                "status": "ready",
                "updatedAt": utcnow(),
            },
            "$unset": {"error": ""},
        }
    except Exception as err:
        log.exception("Kit generation failed for %s", kit_id)
        update = {
            "$set": {
                "status": "failed",
                "error": {"code": "GENERATION_FAILED", "message": str(err) or err.__class__.__name__},
                "updatedAt": utcnow(),
            }
        }
    await kits.update_one({"_id": kit_id}, update)


def start_generation(kit_id: ObjectId) -> None:
    task = asyncio.create_task(run_generation(kit_id))
    _running.add(task)
    task.add_done_callback(_running.discard)


async def create_or_reuse(user_id: ObjectId, case: KitInput) -> tuple[dict, bool]:
    kits = get_db().kits
    dedupe_key = make_dedupe_key(user_id, case.jd, case.companyUrl)
    existing = await kits.find_one({"userId": user_id, "dedupeKey": dedupe_key, "status": {"$in": ACTIVE_STATUSES}})
    if existing:
        return {"id": str(existing["_id"]), "status": existing["status"]}, True

    now = utcnow()
    doc = {
        "userId": user_id,
        "status": "pending",
        "input": {"jd": case.jd, "companyUrl": case.companyUrl, "days": case.days},
        "kit": None,
        "meta": None,
        "research": None,
        "warnings": [],
        "practice": {},
        "dedupeKey": dedupe_key,
        "createdAt": now,
        "updatedAt": now,
        "__v": 0,
    }
    result = await kits.insert_one(doc)
    start_generation(result.inserted_id)
    return {"id": str(result.inserted_id), "status": "pending"}, False


# ---- kits ----


@router.post(
    "",
    tags=["Kits"],
    status_code=202,
    summary="Create a kit and start generation",
    description='Returns immediately with status "pending"; generation runs in the background. '
    "Poll GET /api/kits/{id} for progress. An identical in-flight or ready kit is returned with 200 instead.",
    response_model=KitCreated,
    response_model_exclude_none=True,
    responses={200: {"model": KitCreated, "description": "Duplicate submission"}, 400: {"model": ErrorResponse}},
)
async def create_kit(body: KitInput, response: Response, user_id: ObjectId = Depends(current_user_id)):
    created, duplicate = await create_or_reuse(user_id, body)
    if duplicate:
        response.status_code = 200
        created["duplicate"] = True
    return created


@router.post(
    "/batch",
    tags=["Kits"],
    status_code=202,
    summary="Create multiple kits at once (multi-role upload)",
    response_model=BatchCreated,
    response_model_exclude_none=True,
    responses={400: {"model": ErrorResponse}},
)
async def create_batch(body: BatchInput, user_id: ObjectId = Depends(current_user_id)):
    kits = [(await create_or_reuse(user_id, case))[0] for case in body.cases]
    return {"kits": kits}


@router.get("", tags=["Kits"], summary="List the current user's kits", response_model=KitList)
async def list_kits(user_id: ObjectId = Depends(current_user_id)):
    cursor = get_db().kits.find({"userId": user_id}, {"status": 1, "kit.role.title": 1, "kit.source.company": 1, "createdAt": 1, "updatedAt": 1})
    docs = await cursor.sort("createdAt", -1).to_list()
    return {
        "kits": [
            {
                "id": str(d["_id"]),
                "status": d["status"],
                "title": f"{d['kit']['role']['title']} @ {d['kit']['source']['company']}" if d.get("kit") else "Generating…",
                "createdAt": iso(d.get("createdAt")),
                "updatedAt": iso(d.get("updatedAt")),
            }
            for d in docs
        ]
    }


@router.get(
    "/{kit_id}",
    tags=["Kits"],
    summary="Get one kit (full detail, including generation status)",
    responses={200: {"model": KitDocFull}, **NOT_FOUND},
)
async def get_kit(kit_id: str, user_id: ObjectId = Depends(current_user_id)):
    doc = await load_owned(kit_id, user_id)
    if not doc:
        raise ApiError(404, "NOT_FOUND", "Kit not found.")
    return {
        "id": str(doc["_id"]),
        "status": doc["status"],
        "input": doc.get("input"),
        "kit": doc.get("kit"),
        "meta": doc.get("meta"),
        "warnings": doc.get("warnings", []),
        "error": doc.get("error"),
    }


@router.delete("/{kit_id}", tags=["Kits"], status_code=204, summary="Delete a kit", response_class=Response, responses=NOT_FOUND)
async def delete_kit(kit_id: str, user_id: ObjectId = Depends(current_user_id)):
    doc = await load_owned(kit_id, user_id)
    if not doc:
        raise ApiError(404, "NOT_FOUND", "Kit not found.")
    await get_db().kits.delete_one({"_id": doc["_id"]})
    await delete_index(doc["_id"])
    return Response(status_code=204)


# ---- company brief ----


@router.patch("/{kit_id}/brief", tags=["Builder"], summary="Edit the company brief inline", response_model=KitWithMeta, responses=NOT_READY)
async def edit_brief(kit_id: str, body: BriefEdit, user_id: ObjectId = Depends(current_user_id)):
    doc, kit, meta = await load_ready(kit_id, user_id)
    if body.summary is not None:
        kit["company_brief"]["summary"] = body.summary
    if body.what_they_do is not None:
        kit["company_brief"]["what_they_do"] = body.what_they_do
    meta["company_brief"]["state"] = "edited"
    return await persist(doc, kit, meta)


# ---- questions ----


@router.post(
    "/{kit_id}/questions",
    tags=["Builder"],
    status_code=201,
    summary="Add a hand-authored question (always pinned)",
    response_model=KitWithMeta,
    responses=NOT_READY,
)
async def add_question(kit_id: str, body: QuestionCreate, user_id: ObjectId = Depends(current_user_id)):
    doc, kit, meta = await load_ready(kit_id, user_id)
    qid = f"q_manual_{len(kit['questions']) + 1}_{stamp()}"
    question = {
        "id": qid,
        "requirement_ids": valid_requirement_ids(kit, body.requirement_ids),
        "category": body.category,
        "prompt": body.prompt,
        "answer_outline": body.answer_outline,
        "difficulty": body.difficulty,
    }
    kit["questions"].append(question)
    recompute_coverage(kit)
    meta["questions"][qid] = "pinned"  # hand-authored: always protected from regeneration
    return await persist(doc, kit, meta)


@router.put(
    "/{kit_id}/questions/order",
    tags=["Builder"],
    summary="Reorder questions",
    description="`ids` must contain every existing question id exactly once.",
    response_model=KitWithMeta,
    responses={400: {"model": ErrorResponse}, **NOT_READY},
)
async def reorder_questions(kit_id: str, body: Reorder, user_id: ObjectId = Depends(current_user_id)):
    doc, kit, meta = await load_ready(kit_id, user_id)
    by_id = {q["id"]: q for q in kit["questions"]}
    if len(body.ids) != len(by_id) or set(body.ids) != set(by_id):
        raise ApiError(400, "VALIDATION_ERROR", "Order must include every existing question id exactly once.")
    kit["questions"] = [by_id[qid] for qid in body.ids]
    return await persist(doc, kit, meta)


@router.patch(
    "/{kit_id}/questions/{qid}",
    tags=["Builder"],
    summary='Edit a question inline (marks it "edited", protecting it from category regeneration)',
    response_model=KitWithMeta,
    responses={404: {"model": ErrorResponse, "description": "Kit or question not found"}},
)
async def edit_question(kit_id: str, qid: str, body: QuestionEdit, user_id: ObjectId = Depends(current_user_id)):
    doc, kit, meta = await load_ready(kit_id, user_id)
    question = next((q for q in kit["questions"] if q["id"] == qid), None)
    if question is None:
        raise ApiError(404, "QUESTION_NOT_FOUND", "Question not found.")

    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if "requirement_ids" in changes:
        changes["requirement_ids"] = valid_requirement_ids(kit, changes["requirement_ids"])
    question.update(changes)
    recompute_coverage(kit)
    prune_schedule(kit)
    return await persist(doc, kit, mark_edited(meta, "questions", qid))


@router.delete(
    "/{kit_id}/questions/{qid}",
    tags=["Builder"],
    summary="Delete a question (coverage and schedule are recomputed)",
    response_model=KitWithMeta,
    responses=NOT_READY,
)
async def delete_question(kit_id: str, qid: str, user_id: ObjectId = Depends(current_user_id)):
    doc, kit, meta = await load_ready(kit_id, user_id)
    kit["questions"] = [q for q in kit["questions"] if q["id"] != qid]
    recompute_coverage(kit)
    prune_schedule(kit)
    meta["questions"].pop(qid, None)
    return await persist(doc, kit, meta)


@router.post(
    "/{kit_id}/questions/{qid}/pin",
    tags=["Builder"],
    summary="Pin a generated question, protecting it from regeneration without editing it",
    response_model=KitWithMeta,
    responses={404: {"model": ErrorResponse, "description": "Kit or question not found"}},
)
async def pin_question(kit_id: str, qid: str, user_id: ObjectId = Depends(current_user_id)):
    doc, kit, meta = await load_ready(kit_id, user_id)
    if not any(q["id"] == qid for q in kit["questions"]):
        raise ApiError(404, "QUESTION_NOT_FOUND", "Question not found.")
    return await persist(doc, kit, mark_pinned(meta, "questions", qid))


# ---- flashcards ----


@router.post(
    "/{kit_id}/flashcards",
    tags=["Builder"],
    status_code=201,
    summary="Add a hand-authored flashcard (always pinned)",
    response_model=KitWithMeta,
    responses=NOT_READY,
)
async def add_flashcard(kit_id: str, body: FlashcardCreate, user_id: ObjectId = Depends(current_user_id)):
    doc, kit, meta = await load_ready(kit_id, user_id)
    fid = f"f_manual_{len(kit['flashcards']) + 1}_{stamp()}"
    kit["flashcards"].append(
        {"id": fid, "front": body.front, "back": body.back, "requirement_ids": valid_requirement_ids(kit, body.requirement_ids)}
    )
    meta["flashcards"][fid] = "pinned"
    return await persist(doc, kit, meta)


@router.patch(
    "/{kit_id}/flashcards/{fid}",
    tags=["Builder"],
    summary='Edit a flashcard inline (marks it "edited")',
    response_model=KitWithMeta,
    responses={404: {"model": ErrorResponse, "description": "Kit or flashcard not found"}},
)
async def edit_flashcard(kit_id: str, fid: str, body: FlashcardEdit, user_id: ObjectId = Depends(current_user_id)):
    doc, kit, meta = await load_ready(kit_id, user_id)
    card = next((f for f in kit["flashcards"] if f["id"] == fid), None)
    if card is None:
        raise ApiError(404, "FLASHCARD_NOT_FOUND", "Flashcard not found.")

    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if "requirement_ids" in changes:
        changes["requirement_ids"] = valid_requirement_ids(kit, changes["requirement_ids"])
    card.update(changes)
    return await persist(doc, kit, mark_edited(meta, "flashcards", fid))


@router.delete(
    "/{kit_id}/flashcards/{fid}",
    tags=["Builder"],
    summary="Delete a flashcard",
    response_model=KitWithMeta,
    responses=NOT_READY,
)
async def delete_flashcard(kit_id: str, fid: str, user_id: ObjectId = Depends(current_user_id)):
    doc, kit, meta = await load_ready(kit_id, user_id)
    kit["flashcards"] = [f for f in kit["flashcards"] if f["id"] != fid]
    meta["flashcards"].pop(fid, None)
    return await persist(doc, kit, meta)


# ---- regenerate one section ----

KIND_FOR_CATEGORY = {"technical": "technical", "behavioural": "behavioural", "company-fit": "domain"}


@router.post(
    "/{kit_id}/regenerate",
    tags=["Regenerate"],
    summary="Regenerate one section of the kit",
    description='"company_brief" and "schedule" are regenerated wholesale. A question category '
    "(technical, behavioural, system-design, company-fit) only replaces items in that category still in the "
    '"generated" state; anything "edited" or "pinned" survives untouched, and coverage and the schedule are '
    "recomputed afterwards.",
    response_model=KitWithMeta,
    responses={400: {"model": ErrorResponse}, 502: {"model": ErrorResponse, "description": "LLM/provider error"}, **NOT_READY},
)
async def regenerate(kit_id: str, body: RegenerateRequest, user_id: ObjectId = Depends(current_user_id)):
    doc, kit, meta = await load_ready(kit_id, user_id)
    research = doc.get("research")
    section = body.section

    try:
        if section == "company_brief":
            store = await load_index(doc["_id"])
            if not research and store is None:
                raise RuntimeError("No cached research available for this kit.")
            brief = await regenerate_company_brief(kit["source"]["company"], research, store)
            kit["company_brief"]["summary"] = brief.summary
            kit["company_brief"]["what_they_do"] = brief.what_they_do
            meta["company_brief"]["state"] = "generated"

        elif section == "schedule":
            kit["schedule"] = regenerate_schedule(kit["role"]["requirements"], kit["questions"], kit["schedule"]["days_available"])
            meta["schedule"]["state"] = "generated"

        else:
            await _regenerate_category(kit, meta, research, section, await load_index(doc["_id"]))
    except ApiError:
        raise
    except Exception as err:
        log.exception("Regeneration of %s failed", section)
        raise ApiError(502, "REGENERATION_FAILED", str(err) or err.__class__.__name__)

    return await persist(doc, kit, meta)


async def _regenerate_category(kit: dict, meta: dict, research: dict | None, category: str, store) -> None:
    replaceable = {
        q["id"] for q in kit["questions"] if q["category"] == category and not is_protected(meta, "questions", q["id"])
    }

    # Requirements this category is responsible for: everything of the
    # category's kind, plus anything currently covered only by a question that
    # is about to be replaced.
    def is_target(req: dict) -> bool:
        if category != "system-design" and req["kind"] == KIND_FOR_CATEGORY[category]:
            return True
        covering = [q for q in kit["questions"] if req["id"] in q["requirement_ids"]]
        return bool(covering) and all(q["id"] in replaceable for q in covering)

    targets = [r for r in kit["role"]["requirements"] if is_target(r)]
    items = await regenerate_question_category(targets, category, kit["role"]["title"], kit["source"]["company"], research, store)

    kit["questions"] = [q for q in kit["questions"] if q["id"] not in replaceable]
    suffix = stamp()
    for item in items:
        qid = f"q{len(kit['questions']) + 1}_{suffix}"
        kit["questions"].append(
            {
                "id": qid,
                "category": category,
                "prompt": item.prompt,
                "answer_outline": item.answer_outline,
                "difficulty": item.difficulty,
                "requirement_ids": valid_requirement_ids(kit, item.requirement_ids),
            }
        )
        meta["questions"][qid] = "generated"
    for qid in replaceable:
        meta["questions"].pop(qid, None)

    recompute_coverage(kit)
    if meta["schedule"]["state"] != "edited":
        kit["schedule"] = regenerate_schedule(kit["role"]["requirements"], kit["questions"], kit["schedule"]["days_available"])
    else:
        prune_schedule(kit)


# ---- practice mode ----


@router.post(
    "/{kit_id}/practice/{card_id}",
    tags=["Practice"],
    summary="Record how confident the user felt on a flashcard",
    response_model=PracticeLog,
    responses={**NOT_FOUND, 400: {"model": ErrorResponse}},
)
async def record_practice(kit_id: str, card_id: str, body: PracticeAnswer, user_id: ObjectId = Depends(current_user_id)):
    doc = await load_owned(kit_id, user_id)
    if not doc:
        raise ApiError(404, "NOT_FOUND", "Kit not found.")
    practice = copy.deepcopy(doc.get("practice") or {})
    practice[card_id] = {"confidence": body.confidence, "at": iso(utcnow())}
    await get_db().kits.update_one({"_id": doc["_id"]}, {"$set": {"practice": practice, "updatedAt": utcnow()}})
    return {"practice": practice}


@router.get(
    "/{kit_id}/practice/next",
    tags=["Practice"],
    summary="Get the next practice session's card order",
    description="Confidence-weighted ascending order: never-seen cards first, then lowest recorded confidence first.",
    response_model=PracticeNext,
    responses=NOT_READY,
)
async def next_practice(kit_id: str, user_id: ObjectId = Depends(current_user_id)):
    doc, kit, _meta = await load_ready(kit_id, user_id)
    practice = doc.get("practice") or {}
    ordered = sorted(kit["flashcards"], key=lambda c: (practice.get(c["id"]) or {}).get("confidence", 0))
    return {
        "order": [c["id"] for c in ordered],
        "covered": sum(1 for c in ordered if c["id"] in practice),
        "total": len(ordered),
    }


# ---- retrieval (RAG) inspection ----


@router.post(
    "/{kit_id}/search",
    tags=["Retrieval"],
    summary="Semantic search over the kit's indexed research",
    description="Embeds the query and returns the closest chunks from this kit's vector index "
    "(crawled company pages and interview-discussion results), with cosine similarity scores.",
    response_model=SearchResponse,
    responses={404: {"model": ErrorResponse, "description": "Kit not found, or it has no index"}},
)
async def search_kit(kit_id: str, body: SearchRequest, user_id: ObjectId = Depends(current_user_id)):
    doc = await load_owned(kit_id, user_id)
    if not doc:
        raise ApiError(404, "NOT_FOUND", "Kit not found.")
    store = await load_index(doc["_id"])
    if store is None:
        raise ApiError(404, "NO_INDEX", "This kit has no retrieval index (it was generated before indexing existed, or is still generating).")
    hits = await retrieve(store, [body.query], k=body.k, kinds=[body.kind] if body.kind else None)
    return {
        "query": body.query,
        "embeddingModel": getattr(store.embeddings, "name", ""),
        "results": [
            {
                "text": d.page_content,
                "source": d.metadata.get("source", ""),
                "title": d.metadata.get("title", ""),
                "kind": d.metadata.get("kind", ""),
                "score": round(score, 4),
            }
            for d, score in hits
        ],
    }


@router.get(
    "/{kit_id}/trace",
    tags=["Retrieval"],
    summary="How the kit was generated: graph nodes, agent tool calls and index stats",
    response_model=TraceResponse,
    responses={404: {"model": ErrorResponse, "description": "Kit not found, or it has no trace"}},
)
async def kit_trace(kit_id: str, user_id: ObjectId = Depends(current_user_id)):
    doc = await load_owned(kit_id, user_id)
    if not doc:
        raise ApiError(404, "NOT_FOUND", "Kit not found.")
    research = doc.get("research") or {}
    if "trace" not in research:
        raise ApiError(404, "NO_TRACE", "This kit has no generation trace (it was generated before tracing existed).")
    return {"nodes": research["trace"], "toolCalls": research.get("toolCalls", []), "index": research.get("index")}
