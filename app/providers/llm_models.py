"""Shapes the LLM must return. Everything is validated, with lenient defaults, so one odd reply doesn't break a session."""
from typing import Literal

from pydantic import BaseModel, Field, field_validator

TaskKind = Literal["homework", "exam", "deadline", "reminder", "reading", "other"]


def _as_str_list(v):
    if v is None:
        return []
    if isinstance(v, str):
        return [v]
    return [str(x) for x in v if x is not None]


class ActionItem(BaseModel):
    title: str
    due: str | None = None  # ISO date or datetime, as the model resolved it
    kind: TaskKind = "other"
    evidence: str = ""

    @field_validator("kind", mode="before")
    @classmethod
    def _kind(cls, v):
        return v if v in {"homework", "exam", "deadline", "reminder", "reading", "other"} else "other"


class GlossaryItem(BaseModel):
    term: str
    definition: str = ""


class ConceptBlock(BaseModel):
    title: str
    explanation: str = ""
    formulas: list[str] = Field(default_factory=list)
    diagram: str = ""  # short description of the board diagram that goes with this concept
    sources: list[str] = Field(default_factory=list)  # "audio", "board", "textbook"
    board_refs: list[int] = Field(default_factory=list)  # 1-based indexes of the photos used
    stressed: bool = False


class MarkedMoment(BaseModel):
    at_s: float | None = None
    what_was_said: str = ""
    why_it_matters: str = ""


class Doubt(BaseModel):
    question: str
    answer: str = ""  # only from the lecture itself
    covered: bool = False  # False = the lecture did not answer it: ask the teacher
    source: str = "mark"  # mark | whisper


class NotesOut(BaseModel):
    title: str = ""
    summary: str = ""
    key_points: list[str] = Field(default_factory=list)
    action_items: list[ActionItem] = Field(default_factory=list)
    stressed: list[str] = Field(default_factory=list)
    revision_topics: list[str] = Field(default_factory=list)
    glossary: list[GlossaryItem] = Field(default_factory=list)
    concept_blocks: list[ConceptBlock] = Field(default_factory=list)
    marked_moments: list[MarkedMoment] = Field(default_factory=list)
    doubts: list[Doubt] = Field(default_factory=list)

    norm_lists = field_validator("key_points", "stressed", "revision_topics", mode="before")(_as_str_list)


class PartialOut(BaseModel):
    summary: str = ""
    key_points: list[str] = Field(default_factory=list)
    stressed: list[str] = Field(default_factory=list)
    action_items: list[ActionItem] = Field(default_factory=list)

    norm_lists = field_validator("key_points", "stressed", mode="before")(_as_str_list)


class Flag(BaseModel):
    quote: str = ""
    issue: str
    suggestion: str = ""
    confidence: Literal["low", "medium", "high"] = "medium"

    @field_validator("confidence", mode="before")
    @classmethod
    def _conf(cls, v):
        return v if v in {"low", "medium", "high"} else "medium"


class ErrorCheckOut(BaseModel):
    flags: list[Flag] = Field(default_factory=list)


class BoardOut(BaseModel):
    kind: str = "other"
    text: str = ""


class BriefItem(BaseModel):
    topic: str
    why: str = ""
    minutes: int = 5


class BriefOut(BaseModel):
    headline: str = ""
    quick_recap: str = ""
    must_revise: list[BriefItem] = Field(default_factory=list)
    self_test: list[str] = Field(default_factory=list)

    norm_lists = field_validator("self_test", mode="before")(_as_str_list)


class DigestOut(BaseModel):
    headline: str = ""
    summary: str = ""
    learned_today: list[str] = Field(default_factory=list)
    due_soon: list[str] = Field(default_factory=list)
    tomorrow: list[str] = Field(default_factory=list)
    focus_tip: str = ""

    norm_lists = field_validator("learned_today", "due_soon", "tomorrow", mode="before")(_as_str_list)


class AskOut(BaseModel):
    answer: str = ""
    sources: list[str] = Field(default_factory=list)  # session ids actually used

    norm_lists = field_validator("sources", mode="before")(_as_str_list)


class SlotOut(BaseModel):
    subject: str
    teacher: str = ""
    weekday: int  # Monday = 0
    start: str  # HH:MM 24h
    end: str
    room: str = ""


class TimetableOut(BaseModel):
    slots: list[SlotOut] = Field(default_factory=list)


class CardIn(BaseModel):
    front: str
    back: str
    topic: str = ""


class CardsOut(BaseModel):
    cards: list[CardIn] = Field(default_factory=list)


class TestItem(BaseModel):
    __test__ = False
    question: str
    your_answer: str = ""
    correct_answer: str = ""
    correct: bool | None = None  # None = could not tell
    error_type: str = ""  # concept | calculation | careless | misread | time | unattempted | unknown
    topic: str = ""
    fix: str = ""  # how to get it right, step by step but short
    answer_source: str = "unknown"  # key | marked_on_sheet | ai_solved


class TestReviewOut(BaseModel):
    __test__ = False
    summary: str = ""
    score_text: str = ""
    items: list[TestItem] = Field(default_factory=list)
    weak_topics: list[str] = Field(default_factory=list)
    advice: list[str] = Field(default_factory=list)

    norm_lists = field_validator("weak_topics", "advice", mode="before")(_as_str_list)


class GuideTopic(BaseModel):
    topic: str
    key_ideas: list[str] = Field(default_factory=list)


class GuideOut(BaseModel):
    title: str = ""
    overview: str = ""
    outline: list[GuideTopic] = Field(default_factory=list)
    formulas_definitions: list[str] = Field(default_factory=list)
    common_mistakes: list[str] = Field(default_factory=list)
    stressed: list[str] = Field(default_factory=list)
    exam_tips: list[str] = Field(default_factory=list)
    open_doubts: list[str] = Field(default_factory=list)

    norm_lists = field_validator(
        "formulas_definitions", "common_mistakes", "stressed", "exam_tips", "open_doubts", mode="before"
    )(_as_str_list)
