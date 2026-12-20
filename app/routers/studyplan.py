from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user
from ..models import StudyBlock, Subject, User
from ..pipeline.studyplan import block_out, generate_plan, subject_needs, windows_for
from ..timeutil import get_tz, parse_hhmm, to_local, to_utc_naive, utcnow, valid_hhmm

router = APIRouter(prefix="/study-plan", tags=["study plan"])


class WindowIn(BaseModel):
    weekday: int = Field(ge=0, le=6, description="Monday = 0")
    start: str = Field(pattern=r"^\d{1,2}:\d{2}$")
    end: str = Field(pattern=r"^\d{1,2}:\d{2}$")


class SettingsIn(BaseModel):
    weekly_hours: float | None = Field(default=None, ge=0, le=80, description="how many hours a week you want to study outside class")
    windows: list[WindowIn] | None = Field(default=None, description="when you are free to study; [] = back to evenings 18:00-21:00")


class GenerateIn(BaseModel):
    days: int = Field(default=7, ge=1, le=14)


class BlockIn(BaseModel):
    subject_id: str
    start_at: datetime
    end_at: datetime
    note: str = Field(default="", max_length=200)


class BlockPatch(BaseModel):
    start_at: datetime | None = None
    end_at: datetime | None = None
    status: Literal["planned", "done", "skipped"] | None = None
    note: str | None = Field(default=None, max_length=200)


def _naive(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _own_block(db: Session, user: User, block_id: str) -> StudyBlock:
    b = db.get(StudyBlock, block_id)
    if not b or b.user_id != user.id:
        raise HTTPException(404, "Study block not found")
    return b


def _settings(user: User) -> dict:
    return {"weekly_hours": user.study_hours_per_week if user.study_hours_per_week is not None else 8.0,
            "windows": windows_for(user), "custom_windows": bool(user.study_windows)}


@router.get("/settings")
def get_settings_(user: User = Depends(get_current_user)):
    return _settings(user)


@router.put("/settings")
def put_settings(body: SettingsIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if body.weekly_hours is not None:
        user.study_hours_per_week = body.weekly_hours
    if body.windows is not None:
        for w in body.windows:
            if not (valid_hhmm(w.start) and valid_hhmm(w.end)) or parse_hhmm(w.end) <= parse_hhmm(w.start):
                raise HTTPException(422, "Each window needs valid HH:MM times with end after start")
        user.study_windows = [w.model_dump() for w in body.windows] or None
    db.commit()
    return _settings(user)


@router.get("/needs")
def needs(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """How each subject is going and how many hours a week it should get, with the reasons in plain words."""
    return subject_needs(db, user)


@router.get("")
def list_blocks(
    start: date | None = Query(None, alias="from", description="local date, default today"),
    to: date | None = Query(None, description="local date (inclusive), default from + 6 days"),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    tz = get_tz(user.timezone)
    start = start or to_local(utcnow(), tz).date()
    to = to or start + timedelta(days=6)
    lo = to_utc_naive(datetime.combine(start, time(0, 0)), tz)
    hi = to_utc_naive(datetime.combine(to + timedelta(days=1), time(0, 0)), tz)
    rows = db.scalars(select(StudyBlock).where(StudyBlock.user_id == user.id, StudyBlock.start_at >= lo, StudyBlock.start_at < hi)
                      .order_by(StudyBlock.start_at)).all()
    names = {s.id: s.name for s in db.scalars(select(Subject).where(Subject.user_id == user.id))}
    return [block_out(b, names.get(b.subject_id, "")) for b in rows]


@router.post("/generate")
def generate(body: GenerateIn | None = None, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """(Re)make the plan. Replaces only the planner's own upcoming blocks; blocks you added, moved or finished stay."""
    return generate_plan(db, user, (body or GenerateIn()).days)


@router.post("/blocks", status_code=201)
def add_block(body: BlockIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    sub = db.get(Subject, body.subject_id)
    if not sub or sub.user_id != user.id:
        raise HTTPException(404, "Subject not found")
    s, e = _naive(body.start_at), _naive(body.end_at)
    if e <= s:
        raise HTTPException(422, "end_at must be after start_at")
    b = StudyBlock(user_id=user.id, subject_id=sub.id, start_at=s, end_at=e, source="manual", note=body.note)
    db.add(b)
    db.commit()
    return block_out(b, sub.name)


@router.patch("/blocks/{block_id}")
def update_block(block_id: str, body: BlockPatch, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    b = _own_block(db, user, block_id)
    data = body.model_dump(exclude_unset=True)
    if "start_at" in data and data["start_at"]:
        b.start_at, b.source = _naive(data["start_at"]), "manual"  # moved by the student: the planner leaves it alone now
    if "end_at" in data and data["end_at"]:
        b.end_at, b.source = _naive(data["end_at"]), "manual"
    if b.end_at <= b.start_at:
        raise HTTPException(422, "end_at must be after start_at")
    if data.get("status"):
        b.status = data["status"]
    if data.get("note") is not None:
        b.note = data["note"]
    db.commit()
    return block_out(b, b.subject.name)


@router.delete("/blocks/{block_id}", status_code=204)
def delete_block(block_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    db.delete(_own_block(db, user, block_id))
    db.commit()
