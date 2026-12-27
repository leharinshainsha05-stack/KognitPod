"""Capture sessions: start, upload audio chunks / board photos (idempotent), finish, read notes.

The same endpoints serve the pendant (device token), the phone/desktop PWA (user JWT) and the WebSocket stream.
"""
import asyncio
import hashlib
import json
import re
import struct
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response, WebSocket
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..audio import ALL_FORMATS, MIME_TO_FMT
from ..config import get_settings
from ..db import SessionLocal, get_db
from ..deps import Actor, get_actor, get_current_user, raw_body, resolve_token
from ..models import AudioChunk, CaptureSession, Flashcard, Mark, Note, Snapshot, Subject, Task, User, new_id
from ..pipeline.process import process_session
from ..schemas import (
    AudioSavedIn,
    FinishIn,
    MarkIn,
    MarkOut,
    NoteFull,
    NoteOut,
    SessionCreate,
    SessionDetail,
    SessionOut,
    SnapshotOut,
)
from ..services import match_subject
from ..storage import get_storage
from ..timeutil import utcnow

router = APIRouter(prefix="/sessions", tags=["sessions"])
ws_router = APIRouter(tags=["sessions"])

_FMT_ALIASES = {"pcm": "pcm16", "adpcm": "ima_adpcm", "opus": "ogg", "wave": "wav"}
_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")


# ------------------------------------------------------------------ helpers
def resolve_fmt(fmt: str | None, content_type: str | None) -> str:
    if fmt:
        fmt = _FMT_ALIASES.get(fmt.lower().lstrip("."), fmt.lower().lstrip("."))
        if fmt not in ALL_FORMATS:
            raise HTTPException(422, f"Unsupported fmt {fmt!r}. Use one of: {sorted(ALL_FORMATS)}")
        return fmt
    ct = (content_type or "").split(";")[0].strip().lower()
    found = MIME_TO_FMT.get(ct)
    if not found:
        raise HTTPException(
            415, f"Cannot tell the audio format from Content-Type {ct!r}; pass ?fmt= (one of {sorted(ALL_FORMATS)})"
        )
    return found


def _naive_utc(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _build_wav(pcm_data: bytes, sample_rate: int = 16000, channels: int = 1, bits_per_sample: int = 16) -> bytes:
    byte_rate = sample_rate * channels * (bits_per_sample // 8)
    block_align = channels * (bits_per_sample // 8)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm_data),
        b"WAVE",
        b"fmt ",
        16,
        1,  # PCM
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
        b"data",
        len(pcm_data),
    )
    return header + pcm_data


def stitch_session_wav(db: Session, user: User, s: CaptureSession) -> bool:
    """Assemble PCM16/WAV teacher chunks into one playable WAV file for client download & local device storage."""
    storage = get_storage()
    chunks = sorted([c for c in s.chunks if c.track == "teacher"], key=lambda c: c.seq)
    if not chunks:
        return False

    first_fmt = (chunks[0].fmt or "pcm16").lower()
    if first_fmt not in ("pcm16", "wav"):
        # Browser/WebSocket MediaRecorder blobs (webm/ogg/m4a) cannot be safely wrapped in a WAV header
        return False

    pcm_parts: list[bytes] = []
    sample_rate = chunks[0].sample_rate or 16000
    channels = chunks[0].channels or 1

    for idx, c in enumerate(chunks):
        if not c.path:
            continue
        blob = storage.read(c.path)
        if not blob:
            continue
        if c.fmt == "wav" and len(blob) > 44 and blob[:4] == b"RIFF" and blob[8:12] == b"WAVE":
            if idx == 0:
                sr = struct.unpack_from("<I", blob, 24)[0]
                ch = struct.unpack_from("<H", blob, 22)[0]
                if sr:
                    sample_rate = sr
                if ch:
                    channels = ch
            blob = blob[44:]
        pcm_parts.append(blob)

    if not pcm_parts:
        return False

    wav_bytes = _build_wav(b"".join(pcm_parts), sample_rate=sample_rate, channels=channels, bits_per_sample=16)
    rel_path = f"u/{user.id}/s/{s.id}/raw_master.wav"
    saved_path = storage.save(rel_path, wav_bytes)
    s.raw_audio_path = saved_path
    s.raw_audio_mime = "audio/wav"
    s.raw_audio_bytes = len(wav_bytes)
    s.raw_audio_ready = True
    db.commit()
    return True


def _out(s: CaptureSession, chunk_count: int, snapshot_count: int) -> SessionOut:
    raw_url = f"/api/v1/sessions/{s.id}/audio" if s.raw_audio_ready else None
    return SessionOut(
        id=s.id,
        source=s.source,
        mode=s.mode,
        title=s.title,
        subject_id=s.subject_id,
        language=s.language,
        status=s.status,
        error=s.error,
        started_at=s.started_at,
        ended_at=s.ended_at,
        duration_s=s.duration_s,
        raw_audio_ready=bool(s.raw_audio_ready),
        raw_audio_url=raw_url,
        raw_audio_mime=s.raw_audio_mime or "audio/wav",
        raw_audio_bytes=s.raw_audio_bytes,
        raw_audio_saved_on_device=bool(s.raw_audio_saved_on_device),
        raw_audio_saved_at=s.raw_audio_saved_at,
        chunk_count=chunk_count,
        snapshot_count=snapshot_count,
    )


def _get_session(db: Session, user: User, session_id: str) -> CaptureSession:
    s = db.get(CaptureSession, session_id)
    if not s or s.user_id != user.id:
        raise HTTPException(404, "Session not found")
    return s


def _get_session_for_actor(db: Session, actor: Actor, session_id: str) -> CaptureSession:
    s = _get_session(db, actor.user, session_id)
    if actor.device is not None and s.device_id not in (None, actor.device.id):
        raise HTTPException(403, "Device is not bound to this session")
    return s


def store_chunk(
    db: Session,
    user: User,
    s: CaptureSession,
    seq: int,
    fmt: str,
    sample_rate: int,
    channels: int,
    data: bytes,
    claimed_sha: str | None,
    track: str = "teacher",
) -> tuple[str, AudioChunk]:
    """Idempotent: re-sending the same seq with the same bytes is a no-op ('duplicate')."""
    cfg = get_settings()
    if not data:
        raise HTTPException(400, "Empty body")
    if len(data) > cfg.max_chunk_bytes:
        raise HTTPException(413, f"Chunk too large (max {cfg.max_chunk_bytes} bytes)")
    if fmt == "pcm16" and len(data) % 2:
        raise HTTPException(400, "pcm16 data must have an even number of bytes")
    sha = hashlib.sha256(data).hexdigest()
    if claimed_sha and claimed_sha.strip().lower() != sha:
        raise HTTPException(422, "Checksum mismatch: the upload was corrupted, send the chunk again")

    def _existing() -> AudioChunk | None:
        return db.scalar(
            select(AudioChunk).where(
                AudioChunk.session_id == s.id,
                AudioChunk.track == track,
                AudioChunk.seq == seq,
            )
        )

    existing = _existing()
    if existing:
        if existing.sha256 == sha:
            return "duplicate", existing
        raise HTTPException(409, f"A different chunk with seq {seq} already exists")
    if s.status != "recording":
        raise HTTPException(409, f"Session is {s.status}; it no longer accepts audio")

    path = get_storage().save(f"u/{user.id}/s/{s.id}/chunk_{track}_{seq:06d}.bin", data)
    chunk = AudioChunk(
        session_id=s.id,
        track=track,
        seq=seq,
        fmt=fmt,
        sample_rate=sample_rate,
        channels=channels,
        path=path,
        size_bytes=len(data),
        sha256=sha,
    )
    db.add(chunk)
    try:
        db.commit()
    except IntegrityError:  # two retries raced
        db.rollback()
        existing = _existing()
        if existing and existing.sha256 == sha:
            return "duplicate", existing
        raise HTTPException(409, f"A different chunk with seq {seq} already exists")
    return "stored", chunk


def begin_processing(db: Session, s: CaptureSession, ended_at: datetime | None, expected_chunks: int | None) -> bool:
    """recording -> processing. Returns False if it was already past 'recording' (idempotent finish)."""
    if s.status != "recording":
        return False
    db.expire(s, ["chunks", "snapshots"])
    have = set(
        db.scalars(
            select(AudioChunk.seq).where(AudioChunk.session_id == s.id, AudioChunk.track == "teacher")
        ).all()
    )
    if expected_chunks is not None:
        missing = [i for i in range(expected_chunks) if i not in have]
        if missing:
            raise HTTPException(
                409,
                {"message": "Some chunks never arrived; upload them, then finish again", "missing": missing[:500]},
            )
    chunk_total = db.scalar(select(func.count()).where(AudioChunk.session_id == s.id)) or 0
    snap_total = db.scalar(select(func.count()).where(Snapshot.session_id == s.id)) or 0
    if not chunk_total and not snap_total:
        raise HTTPException(400, "Nothing was uploaded for this session")
    s.status = "processing"
    s.error = None
    if ended_at:
        s.ended_at = _naive_utc(ended_at)
    db.commit()
    return True


# ------------------------------------------------------------------ create / list / read
@router.post("", response_model=SessionOut, status_code=201)
def create_session(body: SessionCreate, actor: Actor = Depends(get_actor), db: Session = Depends(get_db)):
    user = actor.user
    if not user.consent_recording:
        raise HTTPException(
            403,
            "Recording consent has not been given. The student must enable it in the app "
            "(PATCH /me {\"consent_recording\": true}) after confirming they have permission to record.",
        )
    started = _naive_utc(body.started_at) if body.started_at else utcnow()
    if started > utcnow() + timedelta(minutes=5):
        started = utcnow()
    subject_id = body.subject_id
    if subject_id:
        subject = db.get(Subject, subject_id)
        if not subject or subject.user_id != user.id:
            raise HTTPException(404, "Subject not found")
    else:
        matched = match_subject(db, user, started)
        subject_id = matched.id if matched else None
    s = CaptureSession(
        user_id=user.id,
        device_id=actor.device.id if actor.device else None,
        subject_id=subject_id,
        source=body.source,
        mode=body.mode,
        title=body.title.strip(),
        language=body.language,
        started_at=started,
    )
    db.add(s)
    db.commit()
    return _out(s, 0, 0)


@router.get("", response_model=list[SessionOut])
def list_sessions(
    status: str | None = None,
    subject_id: str | None = None,
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = select(CaptureSession).where(CaptureSession.user_id == user.id)
    if status:
        q = q.where(CaptureSession.status == status)
    if subject_id:
        q = q.where(CaptureSession.subject_id == subject_id)
    rows = db.scalars(q.order_by(CaptureSession.started_at.desc()).limit(limit).offset(offset)).all()
    ids = [r.id for r in rows]
    chunk_counts = (
        dict(
            db.execute(select(AudioChunk.session_id, func.count()).where(AudioChunk.session_id.in_(ids)).group_by(AudioChunk.session_id)).all()
        )
        if ids
        else {}
    )
    snap_counts = (
        dict(
            db.execute(select(Snapshot.session_id, func.count()).where(Snapshot.session_id.in_(ids)).group_by(Snapshot.session_id)).all()
        )
        if ids
        else {}
    )
    return [_out(r, chunk_counts.get(r.id, 0), snap_counts.get(r.id, 0)) for r in rows]


@router.get("/{session_id}", response_model=SessionDetail)
def get_session(session_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = _get_session(db, user, session_id)
    base = _out(s, len(s.chunks), len(s.snapshots))
    return SessionDetail(
        **base.model_dump(),
        note=NoteOut.model_validate(s.note) if s.note else None,
        snapshots=[SnapshotOut.model_validate(x) for x in s.snapshots],
        marks=[MarkOut.model_validate(m) for m in s.marks],
        chunks_transcribed=sum(1 for c in s.chunks if c.transcribed),
        chunks_failed=sum(1 for c in s.chunks if c.error and not c.transcribed),
    )


@router.get("/{session_id}/audio")
def get_session_audio(session_id: str, request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Stream the stitched raw audio file for playback and local save on the user's device."""
    s = _get_session(db, user, session_id)
    if not s.raw_audio_ready or not s.raw_audio_path:
        raise HTTPException(404, "Raw audio is not ready yet")
    data = get_storage().read(s.raw_audio_path)
    if not data:
        raise HTTPException(404, "Raw audio bytes are no longer on the server")

    total = len(data)
    mime = s.raw_audio_mime or "audio/wav"
    range_header = request.headers.get("range")
    if range_header:
        m = _RANGE_RE.match(range_header.strip())
        if not m:
            raise HTTPException(416, "Invalid Range header")
        start_s, end_s = m.groups()
        start = int(start_s) if start_s else 0
        end = int(end_s) if end_s else total - 1
        if start >= total or end < start:
            raise HTTPException(416, "Requested range not satisfiable", headers={"Content-Range": f"bytes */{total}"})
        end = min(end, total - 1)
        part = data[start : end + 1]
        return Response(
            part,
            status_code=206,
            media_type=mime,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes {start}-{end}/{total}",
                "Content-Length": str(len(part)),
                "Cache-Control": "no-store",
            },
        )

    def _iter():
        step = 65536
        for i in range(0, total, step):
            yield data[i : i + step]

    return StreamingResponse(
        _iter(),
        media_type=mime,
        headers={
            "Accept-Ranges": "bytes",
            "Content-Length": str(total),
            "Cache-Control": "no-store",
        },
    )


@router.post("/{session_id}/audio-saved", response_model=SessionOut)
def mark_audio_saved_on_device(
    session_id: str,
    body: AudioSavedIn | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Confirm the user's device (IndexedDB / app storage) has persisted the raw audio locally."""
    s = _get_session(db, user, session_id)
    body = body or AudioSavedIn()
    s.raw_audio_saved_on_device = True
    s.raw_audio_saved_at = utcnow()
    if body.mime:
        s.raw_audio_mime = body.mime
    db.commit()
    return _out(s, len(s.chunks), len(s.snapshots))


@router.get("/{session_id}/transcript")
def get_transcript(session_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = _get_session(db, user, session_id)
    note = s.note
    ordered_chunks = sorted(s.chunks, key=lambda c: (c.track or "", c.seq))
    return {
        "session_id": s.id,
        "text": note.transcript if note else "",
        "chunks": [
            {
                "seq": c.seq,
                "track": c.track,
                "text": c.text,
                "segments": c.segments,
                "language": c.detected_language,
                "error": c.error,
            }
            for c in ordered_chunks
        ],
    }


@router.get("/{session_id}/note", response_model=NoteFull)
def get_note(session_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = _get_session(db, user, session_id)
    if not s.note:
        raise HTTPException(404, f"No notes yet (session is {s.status})")
    return s.note


# ------------------------------------------------------------------ uploads
@router.post("/{session_id}/chunks", status_code=201)
def upload_chunk(
    session_id: str,
    request: Request,
    response: Response,
    seq: int = Query(..., ge=0, description="0,1,2,... in recording order"),
    fmt: str | None = Query(None, description="pcm16 | ima_adpcm | wav | webm | ogg | mp3 | m4a | flac. Optional if Content-Type says it."),
    sample_rate: int = Query(16000, ge=8000, le=48000, description="only for pcm16 / ima_adpcm"),
    channels: int = Query(1, ge=1, le=2),
    track: Literal["teacher", "student"] = Query("teacher", description="'student' = the second (whisper) microphone, sent as its own mono stream with its own seq numbers"),
    data: bytes = Depends(raw_body),
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    """Raw audio in the request body. Safe to retry: the same seq + same bytes returns status 'duplicate'.
    Optional header `X-Content-SHA256` lets the server reject corrupted uploads."""
    s = _get_session_for_actor(db, actor, session_id)
    status, chunk = store_chunk(
        db,
        actor.user,
        s,
        seq,
        resolve_fmt(fmt, request.headers.get("content-type")),
        sample_rate,
        channels,
        data,
        request.headers.get("x-content-sha256"),
        track,
    )
    if status == "duplicate":
        response.status_code = 200
    return {"seq": chunk.seq, "track": chunk.track, "status": status, "bytes": chunk.size_bytes, "sha256": chunk.sha256}


_IMAGE_MAGIC = [(b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png")]


def _sniff_image(data: bytes) -> str | None:
    for magic, mime in _IMAGE_MAGIC:
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


@router.post("/{session_id}/snapshots", response_model=SnapshotOut, status_code=201)
def upload_snapshot(
    session_id: str,
    captured_at: datetime | None = Query(None, description="ISO time the photo was taken (offline sync)"),
    kind: Literal["whiteboard", "slide", "textbook", "notes", "other"] | None = Query(None, description="what the photo shows, if the pendant/app knows"),
    concept_block_id: str | None = Query(None, description="Link a deferred notebook/textbook photo directly to a Concept Block"),
    data: bytes = Depends(raw_body),
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    """Board / page photo as the raw request body (Content-Type image/jpeg)."""
    s = _get_session_for_actor(db, actor, session_id)
    if not data:
        raise HTTPException(400, "Empty body")
    if len(data) > get_settings().max_image_bytes:
        raise HTTPException(413, "Image too large")
    mime = _sniff_image(data)
    if not mime:
        raise HTTPException(415, "Not a JPEG/PNG/WebP image")
    sha = hashlib.sha256(data).hexdigest()
    dup = db.scalar(select(Snapshot).where(Snapshot.session_id == s.id, Snapshot.sha256 == sha))
    if dup:
        return dup

    is_deferred_book_photo = kind in ("textbook", "notes") or concept_block_id is not None
    if s.status != "recording" and not (is_deferred_book_photo and s.status == "ready"):
        raise HTTPException(409, f"Session is {s.status}; it no longer accepts photos")

    snap_id = new_id()
    ext = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[mime]
    path = get_storage().save(f"u/{actor.user.id}/s/{s.id}/snap_{snap_id}.{ext}", data)
    snap = Snapshot(
        id=snap_id,
        session_id=s.id,
        mime=mime,
        size_bytes=len(data),
        sha256=sha,
        kind=kind,
        concept_block_id=concept_block_id,
        path=path,
        captured_at=_naive_utc(captured_at) if captured_at else None if is_deferred_book_photo else utcnow(),
    )
    db.add(snap)
    db.commit()
    return snap


@router.get("/{session_id}/snapshots/{snapshot_id}/image")
def get_snapshot_image(session_id: str, snapshot_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = _get_session(db, user, session_id)
    snap = db.get(Snapshot, snapshot_id)
    if not snap or snap.session_id != s.id or not snap.path:
        raise HTTPException(404, "Snapshot not found")
    return Response(get_storage().read(snap.path), media_type=snap.mime)


@router.post("/{session_id}/marks", response_model=MarkOut, status_code=201)
def add_mark(session_id: str, body: MarkIn, actor: Actor = Depends(get_actor), db: Session = Depends(get_db)):
    """The pendant's push-button: 'important' (short press) or 'doubt' (long press), with seconds since recording started.
    Safe to retry: the same kind within 1 second of an existing mark is returned instead of duplicated."""
    s = _get_session_for_actor(db, actor, session_id)
    if s.status != "recording":
        raise HTTPException(409, f"Session is {s.status}; it no longer accepts marks")
    for m in s.marks:
        if m.kind == body.kind and abs(m.offset_s - body.offset_s) < 1.0:
            return m
    mark = Mark(session_id=s.id, offset_s=body.offset_s, kind=body.kind, label=body.label.strip())
    db.add(mark)
    db.commit()
    return mark


# ------------------------------------------------------------------ finish / reprocess / delete
@router.post("/{session_id}/finish", response_model=SessionOut)
def finish_session(
    session_id: str,
    background: BackgroundTasks,
    body: FinishIn | None = None,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    """Stop recording and start the AI pipeline (which stitches raw audio before STT). Idempotent."""
    s = _get_session_for_actor(db, actor, session_id)
    body = body or FinishIn()
    if begin_processing(db, s, body.ended_at, body.expected_chunks):
        background.add_task(process_session, s.id)
    return _out(s, len(s.chunks), len(s.snapshots))


@router.post("/{session_id}/reprocess", response_model=SessionOut)
def reprocess_session(session_id: str, background: BackgroundTasks, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Retry a failed session (only chunks that failed are re-transcribed) or regenerate notes."""
    s = _get_session(db, user, session_id)
    if s.status not in ("ready", "failed"):
        raise HTTPException(409, f"Session is {s.status}")
    if not s.raw_audio_ready:
        stitch_session_wav(db, user, s)
    s.status, s.error = "processing", None
    db.commit()
    background.add_task(process_session, s.id)
    return _out(s, len(s.chunks), len(s.snapshots))


@router.delete("/{session_id}", status_code=204)
def delete_session(session_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Deletes the recording, transcript, notes, photos and the tasks the AI created from it."""
    s = _get_session(db, user, session_id)
    if s.status == "processing":
        raise HTTPException(409, "Session is being processed; try again in a moment")
    db.execute(delete(Task).where(Task.session_id == s.id, Task.source == "ai"))
    db.execute(delete(Flashcard).where(Flashcard.session_id == s.id, Flashcard.source == "lecture"))
    folder = f"u/{user.id}/s/{s.id}"
    db.delete(s)
    db.commit()
    get_storage().delete_tree(folder)


# ------------------------------------------------------------------ websocket (desktop / browser streaming)
@ws_router.websocket("/ws/sessions/{session_id}")
async def stream_session(
    ws: WebSocket,
    session_id: str,
    token: str = Query(...),
    fmt: str = Query("webm"),
    sample_rate: int = Query(16000),
    channels: int = Query(1),
):
    """Send each MediaRecorder blob as a BINARY message; the server acks with {"type":"ack","seq":n}.
    Send the text message {"type":"finish"} to stop and start processing."""
    db = SessionLocal()
    try:
        actor = await run_in_threadpool(resolve_token, db, token)
        s = await run_in_threadpool(db.get, CaptureSession, session_id) if actor else None
        if not actor or not s or s.user_id != actor.user.id:
            await ws.close(code=4401)
            return
        try:
            fmt = resolve_fmt(fmt, None)
        except HTTPException:
            await ws.close(code=4400)
            return
        await ws.accept()
        next_seq = await run_in_threadpool(
            lambda: db.scalar(select(func.max(AudioChunk.seq)).where(AudioChunk.session_id == s.id, AudioChunk.track == "teacher"))
        )
        next_seq = 0 if next_seq is None else next_seq + 1
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                try:
                    status, chunk = await run_in_threadpool(
                        store_chunk, db, actor.user, s, next_seq, fmt, sample_rate, channels, msg["bytes"], None
                    )
                except HTTPException as e:
                    await ws.send_json({"type": "error", "detail": e.detail})
                    continue
                await ws.send_json({"type": "ack", "seq": chunk.seq, "status": status})
                next_seq += 1
            elif msg.get("text") is not None:
                try:
                    cmd = json.loads(msg["text"])
                except ValueError:
                    continue
                if cmd.get("type") == "finish":
                    try:
                        started = await run_in_threadpool(begin_processing, db, s, None, None)
                    except HTTPException as e:
                        await ws.send_json({"type": "error", "detail": e.detail})
                        continue
                    if started:
                        asyncio.get_running_loop().run_in_executor(None, process_session, s.id)
                    await ws.send_json({"type": "finished", "session_id": s.id})
                    await ws.close()
                    break
    finally:
        db.close()