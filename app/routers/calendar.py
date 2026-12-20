from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user
from ..ics import build_calendar
from ..models import StudyBlock, Task, User
from ..security import new_calendar_token
from ..services import user_slots
from ..timeutil import utcnow

router = APIRouter(prefix="/calendar", tags=["calendar"])


@router.get("/feed/{token}.ics")
def feed(token: str, revise: bool = True, db: Session = Depends(get_db)):
    """Subscribe to this URL in Google/Apple/Outlook Calendar. Contains the weekly timetable, an evening-before
    revision reminder per class, your planned study blocks, and every open task that has a due date. The secret token is the only credential."""
    user = db.scalar(select(User).where(User.calendar_token == token))
    if not user:
        raise HTTPException(404, "Unknown calendar")
    tasks = db.scalars(select(Task).where(Task.user_id == user.id, Task.done.is_(False), Task.due_at.is_not(None))).all()
    blocks = db.scalars(select(StudyBlock).where(StudyBlock.user_id == user.id, StudyBlock.status == "planned",
                                                 StudyBlock.end_at >= utcnow() - timedelta(days=1))).all()
    body = build_calendar(user, user_slots(db, user), tasks, include_revision=revise, blocks=blocks)
    return Response(body, media_type="text/calendar; charset=utf-8", headers={"Cache-Control": "private, max-age=300"})


@router.get("/info")
def info(request: Request, user: User = Depends(get_current_user)):
    base = str(request.base_url).rstrip("/")
    return {"feed_url": f"{base}/api/v1/calendar/feed/{user.calendar_token}.ics"}


@router.post("/rotate-token")
def rotate(request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Invalidate the old feed URL (use if it leaked) and get a new one."""
    user.calendar_token = new_calendar_token()
    db.commit()
    base = str(request.base_url).rstrip("/")
    return {"feed_url": f"{base}/api/v1/calendar/feed/{user.calendar_token}.ics"}
