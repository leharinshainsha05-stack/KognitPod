from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..deps import get_current_user
from ..ics import parse_ics
from ..models import Subject, TimetableSlot, User
from ..providers import get_llm
from ..providers.llm_models import TimetableOut
from ..schemas import SlotIn, SlotOut, SlotPatch, SubjectIn, SubjectOut, SubjectPatch
from ..services import next_slot, user_slots
from ..timeutil import valid_hhmm, parse_hhmm

router = APIRouter(tags=["subjects & timetable"])


# ------------------------------------------------------------------ subjects
@router.get("/subjects", response_model=list[SubjectOut])
def list_subjects(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return db.scalars(select(Subject).where(Subject.user_id == user.id).order_by(Subject.name)).all()


@router.post("/subjects", response_model=SubjectOut, status_code=201)
def create_subject(body: SubjectIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    subject = Subject(user_id=user.id, **body.model_dump())
    db.add(subject)
    db.commit()
    return subject


def _own_subject(db: Session, user: User, subject_id: str) -> Subject:
    subject = db.get(Subject, subject_id)
    if not subject or subject.user_id != user.id:
        raise HTTPException(404, "Subject not found")
    return subject


@router.patch("/subjects/{subject_id}", response_model=SubjectOut)
def update_subject(subject_id: str, body: SubjectPatch, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    subject = _own_subject(db, user, subject_id)
    for k, v in body.model_dump(exclude_unset=True).items():
        if v is not None or k == "exam_date":  # exam_date may be set back to null
            setattr(subject, k, v)
    db.commit()
    return subject


@router.delete("/subjects/{subject_id}", status_code=204)
def delete_subject(subject_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Recordings of this subject are kept (they just become unassigned); its timetable slots are removed."""
    subject = _own_subject(db, user, subject_id)
    from ..models import CaptureSession

    for s in db.scalars(select(CaptureSession).where(CaptureSession.subject_id == subject.id)):
        s.subject_id = None
    db.delete(subject)
    db.commit()


# ------------------------------------------------------------------ timetable
@router.get("/timetable", response_model=list[SlotOut])
def get_timetable(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return user_slots(db, user)


def _validate_times(start: str, end: str) -> None:
    if not (valid_hhmm(start) and valid_hhmm(end)):
        raise HTTPException(422, "Times must be HH:MM (24h)")
    if parse_hhmm(end) <= parse_hhmm(start):
        raise HTTPException(422, "end_time must be after start_time")


@router.post("/timetable/slots", response_model=SlotOut, status_code=201)
def add_slot(body: SlotIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _own_subject(db, user, body.subject_id)
    _validate_times(body.start_time, body.end_time)
    slot = TimetableSlot(user_id=user.id, **body.model_dump())
    db.add(slot)
    db.commit()
    return slot


@router.patch("/timetable/slots/{slot_id}", response_model=SlotOut)
def update_slot(slot_id: str, body: SlotPatch, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Change one class (new room, time, day or subject) without deleting and re-adding it."""
    slot = db.get(TimetableSlot, slot_id)
    if not slot or slot.user_id != user.id:
        raise HTTPException(404, "Slot not found")
    data = body.model_dump(exclude_unset=True)
    data = {k: v for k, v in data.items() if v is not None}
    if "subject_id" in data:
        _own_subject(db, user, data["subject_id"])
    _validate_times(data.get("start_time", slot.start_time), data.get("end_time", slot.end_time))
    for k, v in data.items():
        setattr(slot, k, v)
    db.commit()
    db.refresh(slot)
    return slot


@router.delete("/timetable/slots/{slot_id}", status_code=204)
def delete_slot(slot_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    slot = db.get(TimetableSlot, slot_id)
    if not slot or slot.user_id != user.id:
        raise HTTPException(404, "Slot not found")
    db.delete(slot)
    db.commit()


@router.get("/timetable/next")
def get_next_class(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    found = next_slot(db, user)
    if not found:
        raise HTTPException(404, "No upcoming class: add your timetable first")
    slot, start = found
    return {
        "slot_id": slot.id,
        "subject": SubjectOut.model_validate(slot.subject),
        "starts_at": start.isoformat(),
        "end_time": slot.end_time,
        "room": slot.room,
    }


def _commit_slots(db: Session, user: User, proposed: list[dict], replace: bool) -> dict:
    if replace:
        db.execute(delete(TimetableSlot).where(TimetableSlot.user_id == user.id))
        db.flush()
    by_name = {s.name.lower(): s for s in db.scalars(select(Subject).where(Subject.user_id == user.id))}
    existing = {(s.subject_id, s.weekday, s.start_time) for s in user_slots(db, user)}
    created_subjects = created_slots = 0
    for p in proposed:
        if not (valid_hhmm(p["start"]) and valid_hhmm(p["end"])) or not 0 <= int(p["weekday"]) <= 6:
            continue
        if parse_hhmm(p["end"]) <= parse_hhmm(p["start"]):
            continue
        subject = by_name.get(p["subject"].lower())
        if subject is None:
            subject = Subject(user_id=user.id, name=p["subject"][:160], teacher=p.get("teacher", "")[:160])
            db.add(subject)
            db.flush()
            by_name[p["subject"].lower()] = subject
            created_subjects += 1
        key = (subject.id, int(p["weekday"]), p["start"])
        if key in existing:
            continue
        existing.add(key)
        db.add(
            TimetableSlot(
                user_id=user.id,
                subject_id=subject.id,
                weekday=int(p["weekday"]),
                start_time=p["start"],
                end_time=p["end"],
                room=p.get("room", "")[:80],
            )
        )
        created_slots += 1
    db.commit()
    return {"subjects_created": created_subjects, "slots_created": created_slots}


@router.post("/timetable/import-ics")
async def import_ics(
    request: Request,
    file: UploadFile | None = File(default=None),
    replace: bool = Query(False, description="Delete the existing timetable first"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Upload an .ics file (multipart `file`) or POST the raw text/calendar body. Each event's weekday and time become a weekly slot."""
    data = await file.read() if file else await request.body()
    if not data:
        raise HTTPException(400, "Empty calendar")
    if len(data) > 2_000_000:
        raise HTTPException(413, "Calendar file too large")
    proposed = parse_ics(data.decode("utf-8", errors="replace"), user.timezone)
    if not proposed:
        raise HTTPException(422, "No timed events found in that calendar")
    return {**_commit_slots(db, user, proposed, replace), "found": len(proposed)}


@router.post("/timetable/import-image")
async def import_timetable_image(
    file: UploadFile = File(...),
    commit: bool = Query(False, description="false = just show what was read so the student can confirm"),
    replace: bool = Query(False),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Photo or screenshot of a timetable -> slots, read by the vision model."""
    data = await file.read()
    if len(data) > get_settings().max_image_bytes:
        raise HTTPException(413, "Image too large")
    mime = file.content_type or "image/jpeg"
    if not mime.startswith("image/"):
        raise HTTPException(415, "Upload an image")
    out = get_llm().run("timetable", {}, TimetableOut, images=[(data, mime)])
    proposed = [s.model_dump() for s in out.slots]
    result: dict = {"proposed": proposed, "committed": False}
    if commit:
        result.update(_commit_slots(db, user, proposed, replace), committed=True)
    return result
