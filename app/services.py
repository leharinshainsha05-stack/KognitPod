"""Timetable helpers shared by the routers and the pipeline."""
from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Subject, TimetableSlot, User
from .timeutil import get_tz, parse_hhmm, to_local, utcnow


def _minutes(hhmm: str) -> int:
    t = parse_hhmm(hhmm)
    return t.hour * 60 + t.minute


def user_slots(db: Session, user: User, subject_id: str | None = None) -> list[TimetableSlot]:
    q = select(TimetableSlot).where(TimetableSlot.user_id == user.id)
    if subject_id:
        q = q.where(TimetableSlot.subject_id == subject_id)
    return list(db.scalars(q.order_by(TimetableSlot.weekday, TimetableSlot.start_time)))


def match_subject(db: Session, user: User, started_at_utc: datetime) -> Subject | None:
    """Which class was the student in when this recording started? (15 min tolerance either side)"""
    tz = get_tz(user.timezone)
    local = to_local(started_at_utc, tz)
    minute = local.hour * 60 + local.minute
    best: tuple[int, TimetableSlot] | None = None
    for slot in user_slots(db, user):
        if slot.weekday != local.weekday():
            continue
        start, end = _minutes(slot.start_time), _minutes(slot.end_time)
        if start - 15 <= minute <= end + 15:
            distance = 0 if start <= minute <= end else min(abs(minute - start), abs(minute - end))
            if best is None or distance < best[0]:
                best = (distance, slot)
    return best[1].subject if best else None


def next_slot(
    db: Session, user: User, now_utc: datetime | None = None, subject_id: str | None = None
) -> tuple[TimetableSlot, datetime] | None:
    """Next upcoming class (optionally of one subject). Returns (slot, aware local start datetime)."""
    tz = get_tz(user.timezone)
    now_local = to_local(now_utc or utcnow(), tz)
    slots = user_slots(db, user, subject_id)
    best: tuple[datetime, TimetableSlot] | None = None
    for offset in range(0, 8):
        day = now_local.date() + timedelta(days=offset)
        for slot in slots:
            if slot.weekday != day.weekday():
                continue
            start_local = datetime.combine(day, parse_hhmm(slot.start_time), tzinfo=tz)
            if start_local <= now_local:
                continue
            if best is None or start_local < best[0]:
                best = (start_local, slot)
        if best:
            break
    return (best[1], best[0]) if best else None


def slots_on(db: Session, user: User, day_weekday: int) -> list[TimetableSlot]:
    return [s for s in user_slots(db, user) if s.weekday == day_weekday]


def day_bounds_utc(local_date, tz) -> tuple[datetime, datetime]:
    from .timeutil import to_utc_naive

    start = datetime.combine(local_date, time(0, 0))
    return to_utc_naive(start, tz), to_utc_naive(start + timedelta(days=1), tz)
