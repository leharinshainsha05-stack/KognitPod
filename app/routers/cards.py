from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user
from ..models import CaptureSession, Flashcard, Subject, User
from ..pipeline.cards import schedule
from ..schemas import CardIn, CardOut, CardPatch, ReviewIn
from ..timeutil import utcnow

router = APIRouter(tags=["flashcards"])


def _own(db: Session, user: User, card_id: str) -> Flashcard:
    c = db.get(Flashcard, card_id)
    if not c or c.user_id != user.id:
        raise HTTPException(404, "Card not found")
    return c


@router.get("/cards", response_model=list[CardOut])
def list_cards(
    due: bool = Query(False, description="only cards that are due for review now"),
    subject_id: str | None = None,
    source: str | None = Query(None, description="lecture | mock_test | manual"),
    topic: str | None = Query(None, description="exact topic name (case-insensitive), e.g. one from GET /insights weak_topics"),
    limit: int = Query(50, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = select(Flashcard).where(Flashcard.user_id == user.id)
    if due:
        q = q.where(Flashcard.due_at <= utcnow())
    if subject_id:
        q = q.where(Flashcard.subject_id == subject_id)
    if source:
        q = q.where(Flashcard.source == source)
    if topic:
        q = q.where(func.lower(Flashcard.topic) == topic.strip().lower())
    return db.scalars(q.order_by(Flashcard.due_at).limit(limit)).all()


@router.get("/cards/stats")
def card_stats(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    now = utcnow()
    total = db.scalar(select(func.count()).select_from(Flashcard).where(Flashcard.user_id == user.id)) or 0
    due = db.scalar(select(func.count()).select_from(Flashcard).where(Flashcard.user_id == user.id, Flashcard.due_at <= now)) or 0
    learned = db.scalar(select(func.count()).select_from(Flashcard).where(Flashcard.user_id == user.id, Flashcard.reps >= 3)) or 0
    return {"total": total, "due_now": due, "learned": learned}


@router.post("/cards", response_model=CardOut, status_code=201)
def create_card(body: CardIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if body.subject_id:
        sub = db.get(Subject, body.subject_id)
        if not sub or sub.user_id != user.id:
            raise HTTPException(404, "Subject not found")
    c = Flashcard(user_id=user.id, subject_id=body.subject_id, front=body.front.strip(), back=body.back.strip(),
                  topic=body.topic.strip(), source="manual")
    db.add(c)
    db.commit()
    return c


@router.patch("/cards/{card_id}", response_model=CardOut)
def edit_card(card_id: str, body: CardPatch, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    c = _own(db, user, card_id)
    for k, v in body.model_dump(exclude_unset=True).items():
        if v is not None:
            setattr(c, k, v.strip())
    db.commit()
    return c


@router.post("/cards/{card_id}/review")
def review_card(card_id: str, body: ReviewIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Rate a card: again | hard | good | easy. The server schedules the next review (SM-2 style)."""
    c = _own(db, user, card_id)
    interval = schedule(c, body.rating)
    db.commit()
    return {"card": CardOut.model_validate(c), "next_interval_days": interval}


@router.delete("/cards/{card_id}", status_code=204)
def delete_card(card_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    db.delete(_own(db, user, card_id))
    db.commit()


@router.get("/sessions/{session_id}/cards", response_model=list[CardOut])
def session_cards(session_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = db.get(CaptureSession, session_id)
    if not s or s.user_id != user.id:
        raise HTTPException(404, "Session not found")
    return db.scalars(select(Flashcard).where(Flashcard.session_id == s.id).order_by(Flashcard.created_at)).all()
