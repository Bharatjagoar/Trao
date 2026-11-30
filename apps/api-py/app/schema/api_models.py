"""Request bodies and documented response shapes for the HTTP API."""

from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator

from app.schema.kit_schema import Kit, QuestionCategory


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


class UserOut(BaseModel):
    id: str
    email: str


class UserResponse(BaseModel):
    user: UserOut


class Health(BaseModel):
    ok: bool


# ---- Kits ----


class KitInput(BaseModel):
    jd: str = Field(min_length=1, description="The pasted job description")
    companyUrl: str = Field(description="Company homepage URL")
    days: int = Field(ge=1, le=90, strict=True)

    @field_validator("jd")
    @classmethod
    def _jd_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Job description is required")
        return value

    @field_validator("companyUrl")
    @classmethod
    def _valid_url(cls, value: str) -> str:
        parsed = urlparse(value.strip())
        if not parsed.scheme or not parsed.netloc:
            raise ValueError("A valid company URL is required")
        return value.strip()


class BatchInput(BaseModel):
    cases: list[KitInput] = Field(min_length=1, max_length=25)


class KitCreated(BaseModel):
    id: str
    status: str
    duplicate: bool | None = None


class BatchCreated(BaseModel):
    kits: list[KitCreated]


class KitSummary(BaseModel):
    id: str
    status: Literal["pending", "generating", "ready", "failed"]
    title: str
    createdAt: str | None
    updatedAt: str | None


class KitList(BaseModel):
    kits: list[KitSummary]


class KitDocFull(BaseModel):
    id: str
    status: str
    input: dict[str, Any]
    kit: Kit | None
    meta: dict[str, Any] | None
    warnings: list[str]
    error: ErrorDetail | None = None


class KitWithMeta(BaseModel):
    kit: Kit
    meta: dict[str, Any]


# ---- Builder edits ----


class BriefEdit(BaseModel):
    summary: str | None = None
    what_they_do: str | None = None


class QuestionCreate(BaseModel):
    requirement_ids: list[str] = Field(default_factory=list)
    category: QuestionCategory
    prompt: str = Field(min_length=1)
    answer_outline: str = ""
    difficulty: int = Field(ge=1, le=3, strict=True)


class QuestionEdit(BaseModel):
    prompt: str | None = None
    answer_outline: str | None = None
    difficulty: int | None = Field(default=None, ge=1, le=3, strict=True)
    category: QuestionCategory | None = None
    requirement_ids: list[str] | None = None


class Reorder(BaseModel):
    ids: list[str] = Field(min_length=1, description="Every existing question id, in the desired order, exactly once.")


class FlashcardCreate(BaseModel):
    front: str = Field(min_length=1)
    back: str = Field(min_length=1)
    requirement_ids: list[str] = Field(default_factory=list)


class FlashcardEdit(BaseModel):
    front: str | None = None
    back: str | None = None
    requirement_ids: list[str] | None = None


class RegenerateRequest(BaseModel):
    section: Literal["company_brief", "schedule", "technical", "behavioural", "system-design", "company-fit"]


# ---- Practice ----


class PracticeAnswer(BaseModel):
    confidence: int = Field(ge=1, le=5, strict=True)


class PracticeLog(BaseModel):
    practice: dict[str, Any]


class PracticeNext(BaseModel):
    order: list[str]
    covered: int
    total: int


# ---- Retrieval ----


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    k: int = Field(default=5, ge=1, le=20)
    kind: Literal["company_page", "hiring_page", "discussion", "search_answer"] | None = None


class SearchHit(BaseModel):
    text: str
    source: str
    title: str
    kind: str
    score: float


class SearchResponse(BaseModel):
    query: str
    embeddingModel: str
    results: list[SearchHit]


class TraceResponse(BaseModel):
    nodes: list[dict[str, Any]]
    toolCalls: list[dict[str, Any]]
    index: dict[str, Any] | None
