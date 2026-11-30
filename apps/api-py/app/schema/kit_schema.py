"""Kit structure. Field names and nesting are the public contract: the web app
and the batch CLI output both depend on them, so they must not change."""

from typing import Literal

from pydantic import BaseModel, Field, ValidationError

RequirementKind = Literal["technical", "behavioural", "domain"]
RequirementPriority = Literal["must", "nice"]
QuestionCategory = Literal["technical", "behavioural", "system-design", "company-fit"]

NonEmpty = Field(min_length=1)


class Requirement(BaseModel):
    id: str = NonEmpty
    text: str = NonEmpty
    kind: RequirementKind
    priority: RequirementPriority


class Question(BaseModel):
    id: str = NonEmpty
    requirement_ids: list[str]
    category: QuestionCategory
    prompt: str = NonEmpty
    answer_outline: str
    difficulty: int = Field(ge=1, le=3)


class Flashcard(BaseModel):
    id: str = NonEmpty
    front: str = NonEmpty
    back: str = NonEmpty
    requirement_ids: list[str]


class ScheduleDay(BaseModel):
    day: int = Field(ge=1)
    focus: str
    question_ids: list[str]
    minutes: int = Field(ge=0)


class Schedule(BaseModel):
    days_available: int = Field(ge=1)
    days: list[ScheduleDay]


class Coverage(BaseModel):
    uncovered_requirement_ids: list[str]
    passes: int = Field(ge=0)


class Source(BaseModel):
    company: str
    company_url: str
    role: str
    location: str
    jd_chars: int = Field(ge=0)
    researched_at: str
    pages_used: list[str]


class CompanyBrief(BaseModel):
    summary: str
    what_they_do: str
    sources: list[str]


class Role(BaseModel):
    title: str
    seniority: str
    responsibilities: list[str]
    requirements: list[Requirement]


class Kit(BaseModel):
    source: Source
    company_brief: CompanyBrief
    role: Role
    questions: list[Question]
    flashcards: list[Flashcard]
    schedule: Schedule
    coverage: Coverage


def validate_kit(candidate: dict) -> tuple[bool, list[str]]:
    """Structural validation plus the cross-reference rules: schedule entries
    must point at real questions, and requirement_ids on questions/flashcards
    must point at real requirements."""
    try:
        kit = Kit.model_validate(candidate)
    except ValidationError as err:
        return False, [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in err.errors()]

    errors: list[str] = []
    requirement_ids = {r.id for r in kit.role.requirements}
    question_ids = {q.id for q in kit.questions}

    if len(requirement_ids) != len(kit.role.requirements):
        errors.append("role.requirements contains duplicate ids")
    if len(question_ids) != len(kit.questions):
        errors.append("questions contains duplicate ids")

    for q in kit.questions:
        for rid in q.requirement_ids:
            if rid not in requirement_ids:
                errors.append(f"question {q.id} references unknown requirement {rid}")

    for f in kit.flashcards:
        for rid in f.requirement_ids:
            if rid not in requirement_ids:
                errors.append(f"flashcard {f.id} references unknown requirement {rid}")

    for day in kit.schedule.days:
        for qid in day.question_ids:
            if qid not in question_ids:
                errors.append(f"schedule day {day.day} references unknown question {qid}")

    if len(kit.schedule.days) != kit.schedule.days_available:
        errors.append(
            f"schedule.days has {len(kit.schedule.days)} entries but days_available is {kit.schedule.days_available}"
        )

    for rid in kit.coverage.uncovered_requirement_ids:
        if rid not in requirement_ids:
            errors.append(f"coverage references unknown requirement {rid}")

    return not errors, errors
