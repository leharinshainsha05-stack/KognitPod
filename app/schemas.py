from datetime import date, datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer


def _ser(d: datetime) -> str:
    return d.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z") if d.tzinfo is None else d.isoformat()


UTCDateTime = Annotated[datetime, PlainSerializer(_ser, return_type=str, when_used="json")]

EMAIL_RE = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ------------------------------------------------------------------ auth / user
class RegisterIn(BaseModel):
    email: str = Field(pattern=EMAIL_RE, max_length=255)
    password: str = Field(min_length=8, max_length=200)
    name: str = Field(default="", max_length=120)
    timezone: str | None = None
    consent_recording: bool = False


class LoginIn(BaseModel):
    email: str
    password: str


class UserOut(ORM):
    id: str
    email: str
    name: str
    timezone: str
    consent_recording: bool
    keep_audio: bool
    output_language: str
    created_at: UTCDateTime


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class UserPatch(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    timezone: str | None = None
    consent_recording: bool | None = None
    keep_audio: bool | None = None
    output_language: str | None = Field(default=None, min_length=2, max_length=40, description="e.g. English, Tamil, Hindi: language of generated notes")


class DeleteAccountIn(BaseModel):
    password: str


# ------------------------------------------------------------------ devices
class DeviceCreate(BaseModel):
    name: str = Field(default="KognitPod", max_length=120)


class DeviceOut(ORM):
    id: str
    name: str
    created_at: UTCDateTime
    last_seen_at: UTCDateTime | None
    battery_pct: int | None = None
    firmware: str = ""
    battery_reported_at: UTCDateTime | None = None


class DeviceCreated(DeviceOut):
    token: str  # shown ONCE; only a hash is stored


# ------------------------------------------------------------------ subjects / timetable
class SubjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    teacher: str = Field(default="", max_length=160)
    code: str = Field(default="", max_length=40)
    confidence: int = Field(default=3, ge=1, le=5, description="your own rating: 1 = lost, 5 = confident")
    exam_date: date | None = None


class SubjectPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    teacher: str | None = Field(default=None, max_length=160)
    code: str | None = Field(default=None, max_length=40)
    confidence: int | None = Field(default=None, ge=1, le=5)
    exam_date: date | None = None  # send null to clear


class SubjectOut(ORM):
    id: str
    name: str
    teacher: str
    code: str
    confidence: int = 3
    exam_date: date | None = None


class SlotIn(BaseModel):
    subject_id: str
    weekday: int = Field(ge=0, le=6, description="Monday = 0")
    start_time: str = Field(pattern=r"^\d{1,2}:\d{2}$", description="HH:MM, local time")
    end_time: str = Field(pattern=r"^\d{1,2}:\d{2}$")
    room: str = Field(default="", max_length=80)


class SlotPatch(BaseModel):
    subject_id: str | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    start_time: str | None = Field(default=None, pattern=r"^\d{1,2}:\d{2}$")
    end_time: str | None = Field(default=None, pattern=r"^\d{1,2}:\d{2}$")
    room: str | None = Field(default=None, max_length=80)


class SlotOut(ORM):
    id: str
    subject_id: str
    weekday: int
    start_time: str
    end_time: str
    room: str
    subject: SubjectOut


# ------------------------------------------------------------------ sessions
class SessionCreate(BaseModel):
    source: Literal["pendant", "desktop", "phone", "self_study"] = "pendant"
    mode: Literal["offline", "live"] = "offline"
    title: str = Field(default="", max_length=200)
    subject_id: str | None = None
    language: str | None = Field(default=None, max_length=16, description="ISO code like 'en' or 'ta'; omit to auto-detect")
    started_at: UTCDateTime | None = Field(default=None, description="Set this when syncing a recording made offline")


class FinishIn(BaseModel):
    ended_at: UTCDateTime | None = None
    expected_chunks: int | None = Field(default=None, ge=0, description="If given, finish fails with the list of missing seq numbers")


class AudioSavedIn(BaseModel):
    bytes: int | None = Field(default=None, ge=0)
    mime: str = Field(default="audio/wav", max_length=40)
    storage_kind: Literal["indexeddb", "app_files", "other"] = "indexeddb"


class SnapshotOut(ORM):
    id: str
    captured_at: UTCDateTime
    kind: str | None
    ocr_text: str | None
    error: str | None


class NoteOut(ORM):
    id: str
    title: str
    summary: str
    key_points: list
    concept_blocks: list
    action_items: list
    stressed: list
    marked_moments: list
    doubts: list
    revision_topics: list
    glossary: list
    flags: list
    board_text: str
    language: str = "English"
    created_at: UTCDateTime


class NoteFull(NoteOut):
    transcript: str
    student_voice: str


class SessionOut(BaseModel):
    id: str
    source: str
    mode: Literal["offline", "live"] = "offline"
    title: str
    subject_id: str | None
    language: str | None
    status: str
    error: str | None
    started_at: UTCDateTime
    ended_at: UTCDateTime | None
    duration_s: float | None
    raw_audio_ready: bool = False
    raw_audio_url: str | None = None
    raw_audio_mime: str = "audio/wav"
    raw_audio_bytes: int | None = None
    raw_audio_saved_on_device: bool = False
    raw_audio_saved_at: UTCDateTime | None = None
    chunk_count: int
    snapshot_count: int


class MarkIn(BaseModel):
    offset_s: float = Field(ge=0, le=60 * 60 * 12, description="seconds since the recording started")
    kind: Literal["important", "doubt"] = "important"
    label: str = Field(default="", max_length=200)


class MarkOut(ORM):
    id: str
    offset_s: float
    kind: str
    label: str


class SessionDetail(SessionOut):
    note: NoteOut | None
    snapshots: list[SnapshotOut]
    marks: list[MarkOut]
    chunks_transcribed: int
    chunks_failed: int


# ------------------------------------------------------------------ tasks
class TaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    due_at: UTCDateTime | None = None
    kind: Literal["homework", "exam", "deadline", "reminder", "reading", "other"] = "other"
    session_id: str | None = None


class TaskPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    due_at: UTCDateTime | None = None
    done: bool | None = None
    kind: Literal["homework", "exam", "deadline", "reminder", "reading", "other"] | None = None


class TaskOut(ORM):
    id: str
    session_id: str | None
    title: str
    kind: str
    due_at: UTCDateTime | None
    done: bool
    done_at: UTCDateTime | None
    source: str
    evidence: str
    created_at: UTCDateTime


# ------------------------------------------------------------------ study
class AskIn(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    subject_id: str | None = None


# ------------------------------------------------------------------ cards / tests / device
class CardOut(ORM):
    id: str
    session_id: str | None
    subject_id: str | None
    front: str
    back: str
    topic: str
    source: str
    ease: float
    interval_days: float
    reps: int
    lapses: int
    due_at: UTCDateTime
    last_reviewed_at: UTCDateTime | None


class CardIn(BaseModel):
    front: str = Field(min_length=1, max_length=1000)
    back: str = Field(min_length=1, max_length=2000)
    topic: str = Field(default="", max_length=160)
    subject_id: str | None = None


class CardPatch(BaseModel):
    front: str | None = Field(default=None, min_length=1, max_length=1000)
    back: str | None = Field(default=None, min_length=1, max_length=2000)
    topic: str | None = Field(default=None, max_length=160)


class ReviewIn(BaseModel):
    rating: Literal["again", "hard", "good", "easy"]


class TestReviewOut(ORM):
    __test__ = False
    id: str
    subject_id: str | None
    title: str
    status: str
    error: str | None
    result: dict
    created_at: UTCDateTime


class DeviceHello(BaseModel):
    server_time: UTCDateTime
    consent_recording: bool
    user_timezone: str
    recommended: dict


class HeartbeatIn(BaseModel):
    battery_pct: int | None = Field(default=None, ge=0, le=100)
    firmware: str | None = Field(default=None, max_length=40)