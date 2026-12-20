import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select

from . import __version__
from .config import get_settings
from .db import SessionLocal, init_db
from .models import CaptureSession, TestReview
from .pipeline.process import process_session
from .pipeline.testreview import process_test_review
from .providers.base import ProviderError
from .routers import (auth, calendar, cards, device, devices, privacy, sessions, share, study, studyplan, subjects, tasks,
                      testreviews)

log = logging.getLogger("kognitpod")
API = "/api/v1"


def _resume_interrupted() -> None:
    """If the server restarted mid-processing, pick those sessions up again."""
    db = SessionLocal()
    try:
        ids = list(db.scalars(select(CaptureSession.id).where(CaptureSession.status == "processing")))
        review_ids = list(db.scalars(select(TestReview.id).where(TestReview.status == "processing")))
    finally:
        db.close()
    for sid in ids:
        log.info("resuming interrupted session %s", sid)
        threading.Thread(target=process_session, args=(sid,), daemon=True).start()
    for rid in review_ids:
        log.info("resuming interrupted test review %s", rid)
        threading.Thread(target=process_test_review, args=(rid,), daemon=True).start()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    if settings.env != "dev" and settings.secret_key in ("dev-secret-change-me", "change-me", ""):
        raise RuntimeError("KP_SECRET_KEY must be set to a long random value when KP_ENV is not 'dev'")
    init_db()
    _resume_interrupted()
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="KognitPod API",
        version=__version__,
        description="Backend for the KognitPod study pendant and companion app.",
        lifespan=lifespan,
    )
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins or ["*"],
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["*"],
    )

    for r in (auth.router, devices.router, device.router, subjects.router, sessions.router, share.router, cards.router,
              testreviews.router, tasks.router, study.router, studyplan.router, calendar.router, privacy.router):
        app.include_router(r, prefix=API)
    app.include_router(sessions.ws_router, prefix=API)

    @app.exception_handler(ProviderError)
    async def provider_error(_req: Request, exc: ProviderError):
        return JSONResponse(status_code=502, content={"detail": f"AI service error: {exc}"})

    @app.get("/health", tags=["meta"])
    def health():
        s = get_settings()
        return {"status": "ok", "version": __version__, "asr": s.asr_provider, "llm": s.llm_provider}

    return app


app = create_app()
