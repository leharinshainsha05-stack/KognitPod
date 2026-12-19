from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..deps import get_current_user
from ..models import Flashcard, Subject, TestReview, User, new_id
from ..pipeline.testreview import process_test_review
from ..schemas import TestReviewOut
from ..storage import get_storage
from .sessions import _sniff_image

router = APIRouter(prefix="/test-reviews", tags=["mock-test error fixes"])
MAX_FILES = 8


def _own(db: Session, user: User, review_id: str) -> TestReview:
    r = db.get(TestReview, review_id)
    if not r or r.user_id != user.id:
        raise HTTPException(404, "Test review not found")
    return r


@router.post("", response_model=TestReviewOut, status_code=202)
def create_test_review(
    background: BackgroundTasks,
    files: list[UploadFile] = File(default=[], description="photos of the test sheet pages (JPEG/PNG/WebP), up to 8"),
    typed_text: str = Form("", description="or paste the questions and your answers as text"),
    answer_key: str = Form("", description="optional answer key as text; makes the corrections reliable"),
    subject_id: str | None = Form(None),
    title: str = Form(""),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Upload a mock test / practice sheet. The AI lists every question, your answer, the correct answer and, for
    mistakes, the error type and a fix; mistakes also become flashcards. Poll GET /test-reviews/{id}."""
    cfg = get_settings()
    if not files and not typed_text.strip():
        raise HTTPException(400, "Send at least one photo or some text")
    if len(files) > MAX_FILES:
        raise HTTPException(413, f"At most {MAX_FILES} photos per review")
    if subject_id:
        sub = db.get(Subject, subject_id)
        if not sub or sub.user_id != user.id:
            raise HTTPException(404, "Subject not found")
    review_id = new_id()  # known up front so the photos are stored before any database write
    stored = []
    for i, f in enumerate(files):
        data = f.file.read(cfg.max_image_bytes + 1)
        if len(data) > cfg.max_image_bytes:
            raise HTTPException(413, f"{f.filename}: image too large")
        mime = _sniff_image(data)
        if not mime:
            raise HTTPException(415, f"{f.filename}: not a JPEG/PNG/WebP image (export PDF pages as photos first)")
        ext = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[mime]
        path = get_storage().save(f"u/{user.id}/t/{review_id}/page_{i}.{ext}", data)
        stored.append({"path": path, "mime": mime})
    review = TestReview(id=review_id, user_id=user.id, subject_id=subject_id, title=title.strip()[:200],
                        typed_text=typed_text.strip(), answer_key=answer_key.strip(), status="processing",
                        image_paths=stored)
    db.add(review)
    db.commit()
    background.add_task(process_test_review, review.id)
    return review


@router.get("", response_model=list[TestReviewOut])
def list_reviews(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return db.scalars(select(TestReview).where(TestReview.user_id == user.id).order_by(TestReview.created_at.desc())).all()


@router.get("/{review_id}", response_model=TestReviewOut)
def get_review(review_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _own(db, user, review_id)


@router.post("/{review_id}/reprocess", response_model=TestReviewOut, status_code=202)
def reprocess_review(review_id: str, background: BackgroundTasks, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    r = _own(db, user, review_id)
    if r.status == "processing":
        raise HTTPException(409, "Already processing")
    r.status = "processing"
    db.commit()
    background.add_task(process_test_review, r.id)
    return r


@router.delete("/{review_id}", status_code=204)
def delete_review(review_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    r = _own(db, user, review_id)
    if r.status == "processing":
        raise HTTPException(409, "Still processing; try again in a moment")
    db.execute(delete(Flashcard).where(Flashcard.test_review_id == r.id))
    folder = f"u/{user.id}/t/{r.id}"
    db.delete(r)
    db.commit()
    get_storage().delete_tree(folder)
