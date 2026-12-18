from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user
from ..models import Subject, User
from ..pipeline.study import ask_notes, get_brief, get_digest, get_guide, get_insights, search_notes
from ..schemas import AskIn
from ..services import next_slot

router = APIRouter(tags=["study"])


def _subject(db: Session, user: User, subject_id: str) -> Subject:
    s = db.get(Subject, subject_id)
    if not s or s.user_id != user.id:
        raise HTTPException(404, "Subject not found")
    return s


@router.get("/brief")
def brief(
    subject_id: str,
    refresh: bool = False,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """'Revise this before your next class of <subject>'."""
    return get_brief(db, user, _subject(db, user, subject_id), force=refresh)


@router.get("/brief/next")
def brief_for_next_class(refresh: bool = False, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Brief for whichever class is coming up next on the timetable."""
    found = next_slot(db, user)
    if not found:
        raise HTTPException(404, "No upcoming class: add your timetable first")
    return get_brief(db, user, found[0].subject, force=refresh)


@router.get("/digest")
def digest(
    day: date | None = Query(None, alias="date", description="Local date YYYY-MM-DD; default today"),
    refresh: bool = False,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Daily digest: what you learned, what is due soon, what tomorrow needs."""
    return get_digest(db, user, day, force=refresh)


@router.get("/search")
def search(
    q: str = Query(..., min_length=2),
    subject_id: str | None = None,
    limit: int = Query(10, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    hits = search_notes(db, user, q, subject_id, limit)
    for h in hits:
        h.pop("_note", None)
    return {"query": q, "results": hits}


@router.post("/ask")
def ask(body: AskIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Ask a question; the answer comes only from the student's own notes, with the sessions it used."""
    if body.subject_id:
        _subject(db, user, body.subject_id)
    return ask_notes(db, user, body.question, body.subject_id)


@router.get("/subjects/{subject_id}/guide")
def revision_guide(subject_id: str, refresh: bool = False, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """One merged, error-checked revision guide for a subject: outline, formulas, stressed points,
    your own mock-test mistakes and doubts nobody has answered yet."""
    return get_guide(db, user, _subject(db, user, subject_id), force=refresh)


@router.get("/insights")
def insights(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Home-screen numbers: this week's study, cards due, weak topics (from mock tests and forgotten cards),
    unanswered doubts and the daily streak."""
    return get_insights(db, user)
