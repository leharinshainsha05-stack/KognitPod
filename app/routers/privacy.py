"""Privacy controls: export everything, delete everything."""
import json

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user
from ..models import CaptureSession, Flashcard, StudyBlock, Subject, Task, TestReview, TimetableSlot, User
from ..schemas import DeleteAccountIn
from ..security import verify_password
from ..storage import get_storage

router = APIRouter(prefix="/me", tags=["privacy"])


def _iso(d):
    return d.isoformat() + "Z" if d else None


@router.get("/export")
def export_my_data(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Everything we hold about you, as JSON (raw audio is not kept by default, so it is not in here)."""
    sessions = db.scalars(select(CaptureSession).where(CaptureSession.user_id == user.id).order_by(CaptureSession.started_at)).all()
    data = {
        "user": {"id": user.id, "email": user.email, "name": user.name, "timezone": user.timezone,
                 "consent_recording": user.consent_recording, "keep_audio": user.keep_audio, "created_at": _iso(user.created_at)},
        "subjects": [{"id": s.id, "name": s.name, "teacher": s.teacher, "code": s.code}
                     for s in db.scalars(select(Subject).where(Subject.user_id == user.id))],
        "timetable": [{"subject_id": s.subject_id, "weekday": s.weekday, "start": s.start_time, "end": s.end_time, "room": s.room}
                      for s in db.scalars(select(TimetableSlot).where(TimetableSlot.user_id == user.id))],
        "sessions": [
            {
                "id": s.id, "source": s.source, "title": s.title, "subject_id": s.subject_id, "status": s.status,
                "started_at": _iso(s.started_at), "ended_at": _iso(s.ended_at), "duration_s": s.duration_s,
                "note": None if not s.note else {
                    "title": s.note.title, "summary": s.note.summary, "key_points": s.note.key_points,
                    "action_items": s.note.action_items, "stressed": s.note.stressed,
                    "revision_topics": s.note.revision_topics, "glossary": s.note.glossary, "flags": s.note.flags,
                    "concept_blocks": s.note.concept_blocks, "marked_moments": s.note.marked_moments, "doubts": s.note.doubts,
                    "transcript": s.note.transcript, "student_voice": s.note.student_voice, "board_text": s.note.board_text,
                },
                "marks": [{"offset_s": m.offset_s, "kind": m.kind, "label": m.label} for m in s.marks],
                "shared": bool(s.share_token),
                "snapshots": [{"id": x.id, "captured_at": _iso(x.captured_at), "ocr_text": x.ocr_text} for x in s.snapshots],
            }
            for s in sessions
        ],
        "flashcards": [{"front": c.front, "back": c.back, "topic": c.topic, "source": c.source, "reps": c.reps, "lapses": c.lapses}
                       for c in db.scalars(select(Flashcard).where(Flashcard.user_id == user.id))],
        "test_reviews": [{"title": r.title, "status": r.status, "result": r.result, "created_at": _iso(r.created_at)}
                         for r in db.scalars(select(TestReview).where(TestReview.user_id == user.id))],
        "study_plan": {
            "weekly_hours": user.study_hours_per_week, "windows": user.study_windows,
            "subject_settings": [{"subject_id": s.id, "confidence": s.confidence, "exam_date": s.exam_date.isoformat() if s.exam_date else None}
                                 for s in db.scalars(select(Subject).where(Subject.user_id == user.id))],
            "blocks": [{"subject_id": b.subject_id, "start_at": _iso(b.start_at), "end_at": _iso(b.end_at), "status": b.status, "source": b.source}
                       for b in db.scalars(select(StudyBlock).where(StudyBlock.user_id == user.id))],
        },
        "tasks": [{"title": t.title, "kind": t.kind, "due_at": _iso(t.due_at), "done": t.done, "source": t.source}
                  for t in db.scalars(select(Task).where(Task.user_id == user.id))],
    }
    return Response(
        json.dumps(data, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="kognitpod-export.json"'},
    )


@router.delete("", status_code=204)
def delete_my_account(body: DeleteAccountIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Permanently deletes the account and ALL recordings, photos, transcripts, notes and tasks."""
    if not verify_password(body.password, user.password_hash):
        raise HTTPException(403, "Wrong password")
    if db.scalar(select(CaptureSession.id).where(CaptureSession.user_id == user.id, CaptureSession.status == "processing")):
        raise HTTPException(409, "A recording is still being processed; try again in a minute")
    folder = f"u/{user.id}"
    db.delete(user)
    db.commit()
    get_storage().delete_tree(folder)
