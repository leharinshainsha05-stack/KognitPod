"""Study features built on top of notes: pre-class brief, daily digest, search and ask-your-notes."""
import hashlib
import json
import re
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from collections import Counter

from sqlalchemy import func

from ..models import Brief, CaptureSession, Digest, Flashcard, Guide, Note, Subject, Task, TestReview, User
from ..providers import get_llm
from ..providers.llm_models import AskOut, BriefOut, DigestOut, GuideOut
from ..services import day_bounds_utc, next_slot, slots_on
from ..timeutil import get_tz, to_local, utcnow


def _fp(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def _card(note: Note, s: CaptureSession, tz) -> dict:
    return {
        "session_id": s.id,
        "date": to_local(s.started_at, tz).strftime("%Y-%m-%d"),
        "title": note.title,
        "summary": note.summary,
        "key_points": note.key_points,
        "stressed": note.stressed,
        "revision_topics": note.revision_topics,
    }


# ---------------------------------------------------------------- brief
def get_brief(db: Session, user: User, subject: Subject, force: bool = False) -> dict:
    tz = get_tz(user.timezone)
    rows = db.execute(
        select(Note, CaptureSession)
        .join(CaptureSession, CaptureSession.id == Note.session_id)
        .where(Note.user_id == user.id, CaptureSession.subject_id == subject.id, CaptureSession.status == "ready")
        .order_by(CaptureSession.started_at.desc())
        .limit(3)
    ).all()
    open_tasks = db.execute(
        select(Task)
        .join(CaptureSession, CaptureSession.id == Task.session_id)
        .where(Task.user_id == user.id, Task.done.is_(False), CaptureSession.subject_id == subject.id)
    ).scalars().all()
    nxt = next_slot(db, user, subject_id=subject.id)
    cards = [_card(n, s, tz) for n, s in rows]
    tasks = [{"title": t.title, "due": t.due_at.isoformat() if t.due_at else None} for t in open_tasks]
    fingerprint = _fp({"cards": cards, "tasks": tasks, "lang": user.output_language or "English"})

    cached = db.scalar(select(Brief).where(Brief.user_id == user.id, Brief.subject_id == subject.id))
    if cached and cached.fingerprint == fingerprint and not force:
        content = cached.content
    else:
        if not cards:
            content = BriefOut(headline=f"No recorded classes for {subject.name} yet").model_dump()
        else:
            out = get_llm().run(
                "brief",
                {
                    "subject": subject.name,
                    "teacher": subject.teacher,
                    "next_class": nxt[1].strftime("%A %H:%M") if nxt else None,
                    "notes": cards,
                    "open_tasks": tasks,
                    "output_language": user.output_language or "English",
                },
                BriefOut,
            )
            content = out.model_dump()
        if cached:
            cached.fingerprint, cached.content, cached.created_at = fingerprint, content, utcnow()
        else:
            db.add(Brief(user_id=user.id, subject_id=subject.id, fingerprint=fingerprint, content=content))
        db.commit()

    return {
        "subject": {"id": subject.id, "name": subject.name},
        "next_class": nxt[1].isoformat() if nxt else None,
        "based_on": [c["session_id"] for c in cards],
        **content,
    }


# ---------------------------------------------------------------- digest
def get_digest(db: Session, user: User, local_date=None, force: bool = False) -> dict:
    tz = get_tz(user.timezone)
    now_local = to_local(utcnow(), tz)
    day = local_date or now_local.date()
    start, end = day_bounds_utc(day, tz)

    rows = db.execute(
        select(Note, CaptureSession, Subject)
        .join(CaptureSession, CaptureSession.id == Note.session_id)
        .outerjoin(Subject, Subject.id == CaptureSession.subject_id)
        .where(Note.user_id == user.id, CaptureSession.started_at >= start, CaptureSession.started_at < end)
        .order_by(CaptureSession.started_at)
    ).all()
    sessions = [
        {
            "subject": sub.name if sub else None,
            "title": n.title,
            "summary": n.summary,
            "key_points": n.key_points,
            "stressed": n.stressed,
        }
        for n, _s, sub in rows
    ]

    horizon = utcnow() + timedelta(days=3)
    due = db.scalars(
        select(Task).where(Task.user_id == user.id, Task.done.is_(False), Task.due_at.is_not(None), Task.due_at <= horizon)
        .order_by(Task.due_at)
    ).all()
    due_tasks = [{"title": t.title, "due": to_local(t.due_at, tz).strftime("%a %d %b %H:%M"), "overdue": t.due_at < utcnow()} for t in due]

    tomorrow = []
    for slot in slots_on(db, user, (day + timedelta(days=1)).weekday()):
        brief = get_brief(db, user, slot.subject)
        tomorrow.append(
            {"subject": slot.subject.name, "start": slot.start_time, "room": slot.room, "brief_headline": brief.get("headline", "")}
        )

    payload = {"date": day.isoformat(), "sessions": sessions, "due_tasks": due_tasks, "tomorrow_classes": tomorrow,
               "output_language": user.output_language or "English"}
    fingerprint = _fp(payload)
    cached = db.scalar(select(Digest).where(Digest.user_id == user.id, Digest.date == day.isoformat()))
    if cached and cached.fingerprint == fingerprint and not force:
        content = cached.content
    else:
        if not (sessions or due_tasks or tomorrow):
            content = DigestOut(headline="Nothing recorded or due", summary="No classes were captured and nothing is due soon.").model_dump()
        else:
            content = get_llm().run("digest", payload, DigestOut).model_dump()
        if cached:
            cached.fingerprint, cached.content, cached.created_at = fingerprint, content, utcnow()
        else:
            db.add(Digest(user_id=user.id, date=day.isoformat(), fingerprint=fingerprint, content=content))
        db.commit()
    cards_due = db.scalar(select(func.count()).select_from(Flashcard).where(Flashcard.user_id == user.id, Flashcard.due_at <= utcnow())) or 0
    return {"date": day.isoformat(), "session_ids": [s.id for _n, s, _sub in rows], "cards_due": cards_due, **content}


# ---------------------------------------------------------------- search / ask
_STOP = {
    "the", "and", "for", "are", "was", "what", "when", "how", "why", "who", "which", "that", "this", "with", "from",
    "about", "does", "did", "can", "you", "tell", "explain", "mean", "means", "meaning", "have", "has", "not", "our",
}


def _tokens(q: str) -> list[str]:
    return [t for t in re.findall(r"\w+", q.lower()) if len(t) >= 3 and t not in _STOP]


def _count(text: str, tokens: list[str]) -> int:
    low = text.lower()
    return sum(low.count(t) for t in tokens)


def _snippet(note: Note, tokens: list[str], width: int = 160) -> str:
    for source in (note.transcript, note.board_text, note.summary):
        low = source.lower()
        positions = [low.find(t) for t in tokens if low.find(t) != -1]
        if positions:
            i = min(positions)
            return ("…" if i > width else "") + source[max(0, i - width) : i + width].replace("\n", " ").strip() + "…"
    return note.summary[: 2 * width]


def search_notes(db: Session, user: User, q: str, subject_id: str | None = None, limit: int = 10) -> list[dict]:
    tokens = _tokens(q)
    if not tokens:
        return []
    tz = get_tz(user.timezone)
    query = (
        select(Note, CaptureSession)
        .join(CaptureSession, CaptureSession.id == Note.session_id)
        .where(Note.user_id == user.id)
        .order_by(CaptureSession.started_at.desc())
        .limit(500)
    )
    if subject_id:
        query = query.where(CaptureSession.subject_id == subject_id)
    hits = []
    for note, s in db.execute(query):
        head = " ".join([note.title, note.summary, " ".join(note.key_points), " ".join(note.stressed)])
        score = 3 * _count(head, tokens) + _count(note.transcript, tokens) + _count(note.board_text, tokens)
        if score:
            hits.append(
                {
                    "session_id": s.id,
                    "title": note.title,
                    "subject_id": s.subject_id,
                    "date": to_local(s.started_at, tz).strftime("%Y-%m-%d"),
                    "score": score,
                    "snippet": _snippet(note, tokens),
                    "_note": note,
                }
            )
    hits.sort(key=lambda h: h["score"], reverse=True)
    return hits[:limit]


def ask_notes(db: Session, user: User, question: str, subject_id: str | None = None) -> dict:
    hits = search_notes(db, user, question, subject_id, limit=5)
    if not hits:
        return {"answer": "I could not find anything about this in your notes yet.", "sources": []}
    context = [
        {
            "session_id": h["session_id"],
            "title": h["title"],
            "date": h["date"],
            "summary": h["_note"].summary,
            "key_points": h["_note"].key_points,
            "excerpt": h["snippet"],
        }
        for h in hits
    ]
    out = get_llm().run("ask", {"question": question, "context": context, "output_language": user.output_language or "English"}, AskOut)
    valid = {c["session_id"] for c in context}
    return {"answer": out.answer, "sources": [sid for sid in out.sources if sid in valid]}


# ---------------------------------------------------------------- revision guide
def get_guide(db: Session, user: User, subject: Subject, force: bool = False) -> dict:
    """One merged, error-checked revision guide per subject. Cached until a new class / test / doubt changes the input."""
    rows = db.execute(
        select(Note, CaptureSession)
        .join(CaptureSession, CaptureSession.id == Note.session_id)
        .where(Note.user_id == user.id, CaptureSession.subject_id == subject.id, CaptureSession.status == "ready")
        .order_by(CaptureSession.started_at.desc())
        .limit(12)
    ).all()
    notes = [
        {
            "date": to_local(sess.started_at, get_tz(user.timezone)).strftime("%Y-%m-%d"),
            "title": n.title,
            "summary": n.summary,
            "key_points": n.key_points,
            "concepts": [{"title": b.get("title"), "explanation": b.get("explanation"), "formulas": b.get("formulas", [])} for b in n.concept_blocks],
            "stressed": n.stressed,
            "glossary": n.glossary,
        }
        for n, sess in rows
    ]
    flags = [f for n, _ in rows for f in n.flags]
    open_doubts = [d["question"] for n, _ in rows for d in n.doubts if not d.get("covered")]
    mistakes = []
    for tr in db.scalars(select(TestReview).where(TestReview.user_id == user.id, TestReview.subject_id == subject.id, TestReview.status == "ready")):
        for item in tr.result.get("items", []):
            if item.get("correct") is False:
                mistakes.append(f"{item.get('topic') or 'topic'}: {item.get('question', '')[:120]} ({item.get('error_type') or 'mistake'}): {item.get('fix', '')[:160]}")
    payload = {"subject": subject.name, "output_language": user.output_language or "English", "notes": notes,
               "flags": flags, "mistakes": mistakes[:20], "open_doubts": open_doubts[:15]}
    fingerprint = _fp(payload)
    cached = db.scalar(select(Guide).where(Guide.user_id == user.id, Guide.subject_id == subject.id))
    if cached and cached.fingerprint == fingerprint and not force:
        content = cached.content
    else:
        if not notes:
            content = GuideOut(title=f"No recorded classes for {subject.name} yet").model_dump()
        else:
            content = get_llm().run("guide", payload, GuideOut, max_tokens=8000).model_dump()
        if cached:
            cached.fingerprint, cached.content, cached.created_at = fingerprint, content, utcnow()
        else:
            db.add(Guide(user_id=user.id, subject_id=subject.id, fingerprint=fingerprint, content=content))
        db.commit()
    return {"subject": {"id": subject.id, "name": subject.name}, "based_on": len(notes), **content}


# ---------------------------------------------------------------- insights
def get_insights(db: Session, user: User) -> dict:
    tz = get_tz(user.timezone)
    now = utcnow()
    week_ago = now - timedelta(days=7)

    sessions = db.scalars(select(CaptureSession).where(CaptureSession.user_id == user.id, CaptureSession.started_at >= week_ago)).all()
    minutes = round(sum((x.duration_s or 0) for x in sessions) / 60, 1)
    tasks_done = db.scalar(select(func.count()).select_from(Task).where(Task.user_id == user.id, Task.done_at >= week_ago)) or 0
    cards_total = db.scalar(select(func.count()).select_from(Flashcard).where(Flashcard.user_id == user.id)) or 0
    cards_due = db.scalar(select(func.count()).select_from(Flashcard).where(Flashcard.user_id == user.id, Flashcard.due_at <= now)) or 0

    weak: Counter = Counter()
    for tr in db.scalars(select(TestReview).where(TestReview.user_id == user.id, TestReview.status == "ready")):
        for item in tr.result.get("items", []):
            if item.get("correct") is False and item.get("topic"):
                weak[item["topic"]] += 1
    for topic, lapses in db.execute(select(Flashcard.topic, Flashcard.lapses).where(Flashcard.user_id == user.id, Flashcard.lapses >= 2, Flashcard.topic != "")):
        weak[topic] += lapses
    open_doubts = []
    for n, sess in db.execute(select(Note, CaptureSession).join(CaptureSession, CaptureSession.id == Note.session_id)
                              .where(Note.user_id == user.id).order_by(CaptureSession.started_at.desc()).limit(20)):
        for d in n.doubts:
            if not d.get("covered"):
                open_doubts.append({"session_id": sess.id, "question": d.get("question", "")})

    active_days = {to_local(x.started_at, tz).date() for x in db.scalars(select(CaptureSession).where(CaptureSession.user_id == user.id, CaptureSession.started_at >= now - timedelta(days=60)))}
    active_days |= {to_local(t, tz).date() for (t,) in db.execute(select(Flashcard.last_reviewed_at).where(Flashcard.user_id == user.id, Flashcard.last_reviewed_at.is_not(None), Flashcard.last_reviewed_at >= now - timedelta(days=60)))}
    day = to_local(now, tz).date()
    if day not in active_days:  # today is not over: the streak survives until midnight
        day -= timedelta(days=1)
    streak = 0
    while day in active_days:
        streak += 1
        day -= timedelta(days=1)

    return {
        "week": {"classes_captured": len(sessions), "minutes_captured": minutes, "tasks_done": tasks_done},
        "cards": {"total": cards_total, "due_now": cards_due},
        "weak_topics": [{"topic": t, "mistakes": c} for t, c in weak.most_common(8)],
        "open_doubts": open_doubts[:10],
        "streak_days": streak,
    }
