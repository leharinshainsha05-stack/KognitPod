"""Flashcards: creation from verified notes + a simple spaced-repetition scheduler (SM-2 style)."""
from datetime import datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.orm import Session

from ..models import CaptureSession, Flashcard
from ..providers import get_llm
from ..providers.llm_models import CardsOut, NotesOut
from ..timeutil import utcnow

RATINGS = {"again": 0, "hard": 1, "good": 2, "easy": 3}


def schedule(card: Flashcard, rating: str, now: datetime | None = None) -> float:
    """Update the card in place. Returns the next interval in days (0 = again in 10 minutes)."""
    now = now or utcnow()
    q = RATINGS[rating]
    card.last_reviewed_at = now
    if q == 0:  # forgotten: relearn soon, and make the card a bit "harder"
        card.lapses += 1
        card.reps = 0
        card.interval_days = 0.0
        card.ease = max(1.3, card.ease - 0.2)
        card.due_at = now + timedelta(minutes=10)
        return 0.0
    if card.reps == 0:
        interval = 3.0 if q == 3 else 1.0
    elif card.reps == 1:
        interval = {1: 2.0, 2: 3.0, 3: 5.0}[q]
    elif q == 1:
        interval = max(1.0, card.interval_days * 1.2)
        card.ease = max(1.3, card.ease - 0.15)
    elif q == 2:
        interval = card.interval_days * card.ease
    else:
        interval = card.interval_days * card.ease * 1.3
        card.ease = min(3.0, card.ease + 0.15)
    card.reps += 1
    card.interval_days = round(interval, 2)
    card.due_at = now + timedelta(days=interval)
    return card.interval_days


def make_cards_for_session(db: Session, s: CaptureSession, notes: NotesOut, flags: list[dict]) -> int:
    """Cards come from the notes AFTER the error check, so doubtful statements are skipped or corrected."""
    payload = {
        "subject": s.subject.name if s.subject else None,
        "output_language": s.user.output_language,
        "key_points": notes.key_points,
        "stressed": notes.stressed,
        "glossary": [g.model_dump() for g in notes.glossary],
        "concepts": [{"title": b.title, "explanation": b.explanation, "formulas": b.formulas} for b in notes.concept_blocks],
        "flags": flags,
    }
    out = get_llm().run("cards", payload, CardsOut)
    # regenerate only cards the student has not started reviewing yet
    db.execute(delete(Flashcard).where(Flashcard.session_id == s.id, Flashcard.source == "lecture", Flashcard.reps == 0, Flashcard.lapses == 0))
    existing = {c.front.lower() for c in db.query(Flashcard).filter(Flashcard.session_id == s.id)}
    created = 0
    for c in out.cards[:15]:
        front, back = c.front.strip(), c.back.strip()
        if not front or not back or front.lower() in existing:
            continue
        existing.add(front.lower())
        db.add(Flashcard(user_id=s.user_id, session_id=s.id, subject_id=s.subject_id, front=front[:1000], back=back[:2000],
                         topic=c.topic[:160], source="lecture"))
        created += 1
    return created
