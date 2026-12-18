from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user
from ..models import CaptureSession, Task, User
from ..schemas import TaskIn, TaskOut, TaskPatch
from ..timeutil import utcnow

router = APIRouter(prefix="/tasks", tags=["tasks"])


def _naive(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _own(db: Session, user: User, task_id: str) -> Task:
    t = db.get(Task, task_id)
    if not t or t.user_id != user.id:
        raise HTTPException(404, "Task not found")
    return t


@router.get("", response_model=list[TaskOut])
def list_tasks(
    done: bool | None = None,
    due_before: datetime | None = None,
    session_id: str | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = select(Task).where(Task.user_id == user.id)
    if done is not None:
        q = q.where(Task.done.is_(done))
    if due_before:
        q = q.where(Task.due_at.is_not(None), Task.due_at <= _naive(due_before))
    if session_id:
        q = q.where(Task.session_id == session_id)
    # soonest due first, undated last
    return db.scalars(q.order_by(Task.due_at.is_(None), Task.due_at, Task.created_at)).all()


@router.post("", response_model=TaskOut, status_code=201)
def create_task(body: TaskIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if body.session_id:
        s = db.get(CaptureSession, body.session_id)
        if not s or s.user_id != user.id:
            raise HTTPException(404, "Session not found")
    t = Task(user_id=user.id, title=body.title.strip(), kind=body.kind, due_at=_naive(body.due_at),
             session_id=body.session_id, source="manual")
    db.add(t)
    db.commit()
    return t


@router.patch("/{task_id}", response_model=TaskOut)
def update_task(task_id: str, body: TaskPatch, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    t = _own(db, user, task_id)
    data = body.model_dump(exclude_unset=True)
    if "done" in data and data["done"] is not None:
        t.done = data["done"]
        t.done_at = utcnow() if t.done else None
    if data.get("title"):
        t.title = data["title"].strip()
    if "due_at" in data:
        t.due_at = _naive(data["due_at"])
    if data.get("kind"):
        t.kind = data["kind"]
    db.commit()
    return t


@router.delete("/{task_id}", status_code=204)
def delete_task(task_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    db.delete(_own(db, user, task_id))
    db.commit()
