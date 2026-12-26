import uuid
from datetime import date, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    LargeBinary,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base
from .timeutil import utcnow


def new_id() -> str:
    return uuid.uuid4().hex


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    consent_recording: Mapped[bool] = mapped_column(Boolean, default=False)
    keep_audio: Mapped[bool] = mapped_column(Boolean, default=True)
    output_language: Mapped[str] = mapped_column(String(40), default="English")
    study_hours_per_week: Mapped[float] = mapped_column(Float, default=8.0)  # personal study budget (not class time)
    study_windows: Mapped[list | None] = mapped_column(JSON, nullable=True)  # [{"weekday":0,"start":"18:00","end":"21:00"}]; None = evenings
    calendar_token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    devices = relationship("Device", cascade="all, delete-orphan", back_populates="user")
    subjects = relationship("Subject", cascade="all, delete-orphan", back_populates="user")
    slots = relationship("TimetableSlot", cascade="all, delete-orphan", back_populates="user")
    sessions = relationship("CaptureSession", cascade="all, delete-orphan", back_populates="user")
    tasks = relationship("Task", cascade="all, delete-orphan", back_populates="user")
    briefs = relationship("Brief", cascade="all, delete-orphan")
    digests = relationship("Digest", cascade="all, delete-orphan")
    guides = relationship("Guide", cascade="all, delete-orphan")
    cards = relationship("Flashcard", cascade="all, delete-orphan")
    study_blocks = relationship("StudyBlock", cascade="all, delete-orphan")
    test_reviews = relationship("TestReview", cascade="all, delete-orphan")


class Device(Base):
    __tablename__ = "devices"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120), default="KognitPod")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    battery_pct: Mapped[int | None] = mapped_column(Integer, nullable=True)
    firmware: Mapped[str] = mapped_column(String(40), default="")
    battery_reported_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    user = relationship("User", back_populates="devices")


class Subject(Base):
    __tablename__ = "subjects"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    teacher: Mapped[str] = mapped_column(String(160), default="")
    code: Mapped[str] = mapped_column(String(40), default="")
    confidence: Mapped[int] = mapped_column(Integer, default=3)  # student's own rating, 1 (lost) .. 5 (confident)
    exam_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user = relationship("User", back_populates="subjects")
    slots = relationship("TimetableSlot", cascade="all, delete-orphan", back_populates="subject")


class TimetableSlot(Base):
    __tablename__ = "timetable_slots"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    subject_id: Mapped[str] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"), index=True)
    weekday: Mapped[int] = mapped_column(Integer)  # Monday = 0
    start_time: Mapped[str] = mapped_column(String(5))  # "HH:MM" local
    end_time: Mapped[str] = mapped_column(String(5))
    room: Mapped[str] = mapped_column(String(80), default="")

    user = relationship("User", back_populates="slots")
    subject = relationship("Subject", back_populates="slots")


class CaptureSession(Base):
    """One recording: a lecture, a desktop meeting capture, a phone recording..."""

    __tablename__ = "capture_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    device_id: Mapped[str | None] = mapped_column(ForeignKey("devices.id", ondelete="SET NULL"), nullable=True)
    subject_id: Mapped[str | None] = mapped_column(ForeignKey("subjects.id", ondelete="SET NULL"), nullable=True, index=True)
    source: Mapped[str] = mapped_column(String(16), default="pendant")  # pendant | desktop | phone
    mode: Mapped[str] = mapped_column(String(16), default="offline")    # offline | live
    title: Mapped[str] = mapped_column(String(200), default="")
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="recording", index=True)  # recording|processing|ready|failed
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    raw_audio_path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    raw_audio_mime: Mapped[str] = mapped_column(String(40), default="audio/wav")
    raw_audio_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    raw_audio_ready: Mapped[bool] = mapped_column(Boolean, default=False)
    raw_audio_saved_on_device: Mapped[bool] = mapped_column(Boolean, default=False)
    raw_audio_saved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    share_token: Mapped[str | None] = mapped_column(String(48), unique=True, index=True, nullable=True)
    share_include_images: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user = relationship("User", back_populates="sessions")
    subject = relationship("Subject")
    chunks = relationship("AudioChunk", cascade="all, delete-orphan", order_by="AudioChunk.seq", back_populates="session")
    snapshots = relationship("Snapshot", cascade="all, delete-orphan", order_by="Snapshot.captured_at", back_populates="session")
    marks = relationship("Mark", cascade="all, delete-orphan", order_by="Mark.offset_s", back_populates="session")
    note = relationship("Note", cascade="all, delete-orphan", uselist=False, back_populates="session")
    tasks = relationship("Task", back_populates="session")


class AudioChunk(Base):
    __tablename__ = "audio_chunks"
    __table_args__ = (UniqueConstraint("session_id", "track", "seq", name="uq_chunk_session_track_seq"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(ForeignKey("capture_sessions.id", ondelete="CASCADE"), index=True)
    track: Mapped[str] = mapped_column(String(10), default="teacher")  # teacher mic | student (whisper) mic
    seq: Mapped[int] = mapped_column(Integer)
    fmt: Mapped[str] = mapped_column(String(16), default="pcm16")
    sample_rate: Mapped[int] = mapped_column(Integer, default=16000)
    channels: Mapped[int] = mapped_column(Integer, default=1)
    path: Mapped[str | None] = mapped_column(String(300), nullable=True)  # None once deleted after transcription
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64))
    duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    transcribed: Mapped[bool] = mapped_column(Boolean, default=False)
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    segments: Mapped[list | None] = mapped_column(JSON, nullable=True)
    detected_language: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    session = relationship("CaptureSession", back_populates="chunks")


class Snapshot(Base):
    __tablename__ = "snapshots"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(ForeignKey("capture_sessions.id", ondelete="CASCADE"), index=True)
    path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    mime: Mapped[str] = mapped_column(String(40), default="image/jpeg")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    kind: Mapped[str | None] = mapped_column(String(24), nullable=True)  # whiteboard | slide | notes | other
    concept_block_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ocr_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    session = relationship("CaptureSession", back_populates="snapshots")


class Note(Base):
    __tablename__ = "notes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("capture_sessions.id", ondelete="CASCADE"), unique=True, index=True
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    key_points: Mapped[list] = mapped_column(JSON, default=list)
    action_items: Mapped[list] = mapped_column(JSON, default=list)
    stressed: Mapped[list] = mapped_column(JSON, default=list)  # things the teacher emphasised
    revision_topics: Mapped[list] = mapped_column(JSON, default=list)
    glossary: Mapped[list] = mapped_column(JSON, default=list)
    flags: Mapped[list] = mapped_column(JSON, default=list)  # error-check findings
    concept_blocks: Mapped[list] = mapped_column(JSON, default=list)  # audio explanation + board/textbook refs
    marked_moments: Mapped[list] = mapped_column(JSON, default=list)  # button "important" presses
    doubts: Mapped[list] = mapped_column(JSON, default=list)  # button "doubt" presses + whispered questions
    student_voice: Mapped[str] = mapped_column(Text, default="")
    language: Mapped[str] = mapped_column(String(40), default="English")  # language the prose was written in
    transcript: Mapped[str] = mapped_column(Text, default="")
    board_text: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    session = relationship("CaptureSession", back_populates="note")


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[str | None] = mapped_column(
        ForeignKey("capture_sessions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String(16), default="other")
    due_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    done: Mapped[bool] = mapped_column(Boolean, default=False)
    done_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    source: Mapped[str] = mapped_column(String(8), default="manual")  # ai | manual
    evidence: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user = relationship("User", back_populates="tasks")
    session = relationship("CaptureSession", back_populates="tasks")


class Brief(Base):
    """Cached 'revise this before your next class' brief, one per subject."""

    __tablename__ = "briefs"
    __table_args__ = (UniqueConstraint("user_id", "subject_id", name="uq_brief_user_subject"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    subject_id: Mapped[str] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    content: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Digest(Base):
    __tablename__ = "digests"
    __table_args__ = (UniqueConstraint("user_id", "date", name="uq_digest_user_date"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    date: Mapped[str] = mapped_column(String(10))  # local YYYY-MM-DD
    fingerprint: Mapped[str] = mapped_column(String(64))
    content: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Mark(Base):
    """A press of the pendant's button: 'this is important' or 'I have a doubt here'."""

    __tablename__ = "marks"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(ForeignKey("capture_sessions.id", ondelete="CASCADE"), index=True)
    offset_s: Mapped[float] = mapped_column(Float)  # seconds since the recording started
    kind: Mapped[str] = mapped_column(String(12), default="important")  # important | doubt
    label: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    session = relationship("CaptureSession", back_populates="marks")


class Flashcard(Base):
    __tablename__ = "flashcards"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[str | None] = mapped_column(ForeignKey("capture_sessions.id", ondelete="SET NULL"), nullable=True, index=True)
    test_review_id: Mapped[str | None] = mapped_column(ForeignKey("test_reviews.id", ondelete="SET NULL"), nullable=True, index=True)
    subject_id: Mapped[str | None] = mapped_column(ForeignKey("subjects.id", ondelete="SET NULL"), nullable=True, index=True)
    front: Mapped[str] = mapped_column(Text)
    back: Mapped[str] = mapped_column(Text)
    topic: Mapped[str] = mapped_column(String(160), default="")
    source: Mapped[str] = mapped_column(String(12), default="lecture")  # lecture | mock_test | manual
    ease: Mapped[float] = mapped_column(Float, default=2.5)
    interval_days: Mapped[float] = mapped_column(Float, default=0.0)
    reps: Mapped[int] = mapped_column(Integer, default=0)
    lapses: Mapped[int] = mapped_column(Integer, default=0)
    due_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    last_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TestReview(Base):
    """A mock test / practice sheet the student uploaded, with the AI's mistake breakdown."""

    __tablename__ = "test_reviews"
    __test__ = False  # not a pytest class

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    subject_id: Mapped[str | None] = mapped_column(ForeignKey("subjects.id", ondelete="SET NULL"), nullable=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(12), default="processing")  # processing | ready | failed
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    typed_text: Mapped[str] = mapped_column(Text, default="")
    answer_key: Mapped[str] = mapped_column(Text, default="")
    image_paths: Mapped[list] = mapped_column(JSON, default=list)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Guide(Base):
    """Cached revision guide, one per subject."""

    __tablename__ = "guides"
    __table_args__ = (UniqueConstraint("user_id", "subject_id", name="uq_guide_user_subject"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    subject_id: Mapped[str] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    content: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Blob(Base):
    """File bytes kept in the database (KP_STORAGE=db): for hosts whose disk is wiped on restart."""

    __tablename__ = "blobs"

    path: Mapped[str] = mapped_column(String(500), primary_key=True)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class StudyBlock(Base):
    """One planned slot of the student's OWN study time (separate from the fixed college timetable)."""

    __tablename__ = "study_blocks"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    subject_id: Mapped[str] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"), index=True)
    start_at: Mapped[datetime] = mapped_column(DateTime, index=True)  # naive UTC
    end_at: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(10), default="planned")  # planned | done | skipped
    source: Mapped[str] = mapped_column(String(10), default="auto")  # auto = made by the planner, manual = made/moved by the student
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    subject = relationship("Subject")