"""Mock-test error fixes: photos/text of a test sheet -> per-question breakdown, weak topics, flashcards of the mistakes."""
import logging

from sqlalchemy import delete

from ..db import SessionLocal
from ..models import Flashcard, Subject, TestReview, User
from ..providers import get_llm
from ..providers.llm_models import TestReviewOut
from ..storage import get_storage

log = logging.getLogger("kognitpod.testreview")


def process_test_review(review_id: str) -> None:
    db = SessionLocal()
    try:
        r = db.get(TestReview, review_id)
        if r is None:
            return
        r.status, r.error = "processing", None
        db.commit()
        user = db.get(User, r.user_id)
        subject = db.get(Subject, r.subject_id) if r.subject_id else None
        storage = get_storage()
        images = [(storage.read(p["path"]), p["mime"]) for p in r.image_paths]
        out = get_llm().run(
            "testreview",
            {
                "output_language": user.output_language or "English",
                "subject": subject.name if subject else None,
                "typed_text": r.typed_text,
                "answer_key": r.answer_key,
                "photo_count": len(images),
            },
            TestReviewOut,
            images=images or None,
            max_tokens=8000,
        )
        r.result = out.model_dump()

        # the mistakes become flashcards (tagged, so a wrong AI-solved answer is not presented as certain)
        db.execute(delete(Flashcard).where(Flashcard.test_review_id == r.id, Flashcard.reps == 0))
        for item in out.items:
            if item.correct is False and item.correct_answer.strip() and item.question.strip():
                back = item.correct_answer.strip()
                if item.fix.strip():
                    back += f"\n\nFix: {item.fix.strip()}"
                if item.answer_source == "ai_solved":
                    back += "\n\n(Answer worked out by AI: please verify.)"
                db.add(Flashcard(user_id=r.user_id, subject_id=r.subject_id, test_review_id=r.id, front=item.question.strip()[:1000],
                                 back=back[:2000], topic=item.topic[:160], source="mock_test"))
        if not r.title:
            r.title = (f"{subject.name} test" if subject else "Practice test") + (f" ({out.score_text})" if out.score_text else "")
        r.status = "ready"
        db.commit()
    except Exception as e:  # noqa: BLE001
        log.exception("test review %s failed", review_id)
        db.rollback()
        r = db.get(TestReview, review_id)
        if r is not None:
            r.status, r.error = "failed", f"{type(e).__name__}: {e}"[:500]
            db.commit()
    finally:
        db.close()
