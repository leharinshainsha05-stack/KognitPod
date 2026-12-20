"""The student's OWN study schedule: how much of their free time each subject gets, decided by how that subject is going.

This is separate from the fixed college timetable (`TimetableSlot`). The planner is plain, explainable arithmetic (no AI
call): every subject gets a "need" score from signals the app already has, the weekly study budget is shared out in
proportion to need, and the resulting study blocks are placed into the student's free windows around their classes.
"""
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..models import CaptureSession, Flashcard, Note, StudyBlock, Subject, TestReview, User
from ..services import user_slots
from ..timeutil import get_tz, to_local, to_utc_naive, utcnow

SLOT_MIN = 45  # one study block
MAX_PER_SUBJECT_PER_DAY = 2
DEFAULT_WINDOWS = [{"weekday": d, "start": "18:00", "end": "21:00"} for d in range(7)]
WEIGHTS = {"self": 0.3, "cards": 0.3, "tests": 0.3, "doubts": 0.1}


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def windows_for(user: User) -> list[dict]:
    return user.study_windows if user.study_windows else DEFAULT_WINDOWS


# ---------------------------------------------------------------- how is each subject going?
def subject_needs(db: Session, user: User, now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    tz = get_tz(user.timezone)
    today = to_local(now, tz).date()
    subjects = db.scalars(select(Subject).where(Subject.user_id == user.id).order_by(Subject.name)).all()

    cards: dict[str, list[Flashcard]] = defaultdict(list)
    for c in db.scalars(select(Flashcard).where(Flashcard.user_id == user.id, Flashcard.subject_id.is_not(None))):
        cards[c.subject_id].append(c)

    judged: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # subject -> [wrong, answered]
    for tr in db.scalars(select(TestReview).where(TestReview.user_id == user.id, TestReview.status == "ready",
                                                  TestReview.subject_id.is_not(None))):
        for item in (tr.result or {}).get("items", []):
            if item.get("correct") is None:
                continue
            judged[tr.subject_id][1] += 1
            judged[tr.subject_id][0] += 0 if item["correct"] else 1

    open_doubts: dict[str, int] = defaultdict(int)
    has_notes: set[str] = set()
    for n, s in db.execute(select(Note, CaptureSession).join(CaptureSession, CaptureSession.id == Note.session_id)
                           .where(Note.user_id == user.id, CaptureSession.subject_id.is_not(None))):
        has_notes.add(s.subject_id)
        open_doubts[s.subject_id] += sum(1 for d in n.doubts if not d.get("covered"))

    out = []
    for sub in subjects:
        signals: dict[str, float] = {"self": (5 - (sub.confidence or 3)) / 4}
        reasons = [f"You rated your confidence {sub.confidence or 3}/5"]
        cs = cards.get(sub.id, [])
        if len(cs) >= 3:
            overdue = sum(1 for c in cs if c.due_at <= now) / len(cs)
            lapsed = sum(1 for c in cs if c.lapses > 0) / len(cs)
            signals["cards"] = 0.5 * overdue + 0.5 * lapsed
            if overdue >= 0.25:
                reasons.append(f"{round(overdue * 100)}% of your cards are overdue")
            if lapsed >= 0.25:
                reasons.append(f"You have forgotten {round(lapsed * 100)}% of your cards at least once")
        wrong, answered = judged.get(sub.id, (0, 0))
        if answered >= 3:
            signals["tests"] = wrong / answered
            if wrong:
                reasons.append(f"{wrong} of {answered} mock-test answers were wrong")
        if sub.id in has_notes:
            signals["doubts"] = min(1.0, open_doubts[sub.id] / 5)
            if open_doubts[sub.id]:
                reasons.append(f"{open_doubts[sub.id]} question(s) from lectures are still unanswered")

        total_w = sum(WEIGHTS[k] for k in signals)
        base = sum(WEIGHTS[k] * v for k, v in signals.items()) / total_w
        days_to_exam = (sub.exam_date - today).days if sub.exam_date else None
        mult = 1.0
        if days_to_exam is not None and 0 <= days_to_exam <= 30:
            mult = 1 + (30 - days_to_exam) / 30  # up to 2x on exam day
            reasons.append(f"Exam in {days_to_exam} day(s)")
        out.append({
            "subject_id": sub.id, "name": sub.name, "confidence": sub.confidence or 3,
            "exam_date": sub.exam_date.isoformat() if sub.exam_date else None, "days_to_exam": days_to_exam,
            "signals": {k: round(v, 2) for k, v in signals.items()},
            "need": round(max(0.1, base) * mult, 3), "reasons": reasons,
        })
    total = sum(o["need"] for o in out) or 1.0
    budget = user.study_hours_per_week if user.study_hours_per_week is not None else 8.0
    for o in out:
        o["suggested_hours_per_week"] = round(budget * o["need"] / total * 4) / 4  # nearest 15 min
    return out


# ---------------------------------------------------------------- place the blocks
def _free_slots(db: Session, user: User, start_day: date, days: int, now: datetime, busy: list[tuple[datetime, datetime]]):
    """Chronological list of (start_utc, end_utc) SLOT_MIN-long free slots inside the study windows."""
    tz = get_tz(user.timezone)
    classes = user_slots(db, user)
    wins = windows_for(user)
    slots = []
    for i in range(days):
        day = start_day + timedelta(days=i)
        intervals = []
        for w in wins:
            if int(w["weekday"]) == day.weekday():
                intervals.append((_minutes(w["start"]), _minutes(w["end"])))
        # take away class time on that weekday
        for c in classes:
            if c.weekday != day.weekday():
                continue
            cs, ce = _minutes(c.start_time), _minutes(c.end_time)
            nxt = []
            for a, b in intervals:
                if ce <= a or cs >= b:
                    nxt.append((a, b))
                else:
                    if a < cs:
                        nxt.append((a, cs))
                    if ce < b:
                        nxt.append((ce, b))
            intervals = nxt
        for a, b in sorted(intervals):
            t = a
            while t + SLOT_MIN <= b:
                s_utc = to_utc_naive(datetime.combine(day, time(t // 60, t % 60)), tz)
                e_utc = s_utc + timedelta(minutes=SLOT_MIN)
                if s_utc >= now + timedelta(minutes=10) and not any(s_utc < be and e_utc > bs for bs, be in busy):
                    slots.append((day, s_utc, e_utc))
                t += SLOT_MIN
    return slots


def _largest_remainder(weights: dict[str, float], total: int) -> dict[str, int]:
    s = sum(weights.values()) or 1.0
    raw = {k: total * v / s for k, v in weights.items()}
    out = {k: int(v) for k, v in raw.items()}
    left = total - sum(out.values())
    for k in sorted(raw, key=lambda k: raw[k] - out[k], reverse=True)[:left]:
        out[k] += 1
    return out


def generate_plan(db: Session, user: User, days: int = 7, now: datetime | None = None) -> dict:
    """(Re)plan the next `days` days. Blocks the student made or moved themselves, and finished ones, are never touched."""
    now = now or utcnow()
    tz = get_tz(user.timezone)
    start_day = to_local(now, tz).date()
    horizon = to_utc_naive(datetime.combine(start_day + timedelta(days=days), time(0, 0)), tz)

    # drop only the planner's own future, still-planned blocks
    db.execute(delete(StudyBlock).where(
        StudyBlock.user_id == user.id, StudyBlock.source == "auto", StudyBlock.status == "planned",
        StudyBlock.start_at >= now, StudyBlock.start_at < horizon))
    db.flush()
    kept = db.scalars(select(StudyBlock).where(StudyBlock.user_id == user.id, StudyBlock.start_at < horizon,
                                               StudyBlock.end_at > now)).all()
    busy = [(b.start_at, b.end_at) for b in kept]

    needs = subject_needs(db, user, now)
    if not needs:
        db.commit()
        return {"created": 0, "needs": [], "blocks": []}
    slots = _free_slots(db, user, start_day, days, now, busy)

    weekly_blocks = {n["subject_id"]: n["suggested_hours_per_week"] * 60 / SLOT_MIN for n in needs}
    want = round(sum(weekly_blocks.values()) * days / 7)
    quota = _largest_remainder(weekly_blocks, min(want, len(slots)))
    need_of = {n["subject_id"]: n["need"] for n in needs}

    created: list[StudyBlock] = []
    per_day: dict[tuple[date, str], int] = defaultdict(int)
    prev = None
    for day, s_utc, e_utc in slots:
        choices = [k for k, q in quota.items() if q > 0 and per_day[(day, k)] < MAX_PER_SUBJECT_PER_DAY]
        if not choices:
            continue
        alt = [k for k in choices if k != prev]  # avoid the same subject twice in a row when there is a choice
        pick = max(alt or choices, key=lambda k: (quota[k], need_of[k]))
        quota[pick] -= 1
        per_day[(day, pick)] += 1
        prev = pick
        b = StudyBlock(user_id=user.id, subject_id=pick, start_at=s_utc, end_at=e_utc, source="auto")
        db.add(b)
        created.append(b)
    db.commit()
    names = {n["subject_id"]: n["name"] for n in needs}
    return {
        "created": len(created),
        "needs": needs,
        "blocks": [block_out(b, names.get(b.subject_id, "")) for b in sorted(created, key=lambda b: b.start_at)],
    }


def block_out(b: StudyBlock, subject_name: str) -> dict:
    return {
        "id": b.id, "subject_id": b.subject_id, "subject": subject_name,
        "start_at": b.start_at.isoformat() + "Z", "end_at": b.end_at.isoformat() + "Z",
        "status": b.status, "source": b.source, "note": b.note,
    }
