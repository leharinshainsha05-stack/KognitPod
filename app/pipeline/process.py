"""The heart of the product: recording -> transcript -> board text -> notes -> error check -> cards + tasks."""
import audioop
import io
import logging
import re
import struct
import wave
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..audio import prepare_for_asr
from ..config import get_settings
from ..db import SessionLocal
from ..models import Brief, CaptureSession, Note, Task
from ..providers import get_asr, get_llm
from ..providers.llm_models import BoardOut, ErrorCheckOut, NotesOut, PartialOut
from ..storage import get_storage
from ..timeutil import get_tz, parse_due, to_local, utcnow
from .cards import make_cards_for_session

log = logging.getLogger("kognitpod.pipeline")

MIN_SPEECH_LETTERS = 25  # teacher track
MIN_WHISPER_LETTERS = 8  # student track: whispers are short
MARK_LOOKBACK_S, MARK_LOOKAHEAD_S = 25.0, 8.0  # the button is pressed AFTER the teacher said it
RMS_SILENCE_THRESHOLD = 180.0
MIN_HINT_DURATION_S = 1.5

_HALLUCINATION_EXACT = {
    "",
    ".",
    "...",
    "takk.",
    "takk",
    "gracias.",
    "gracias",
    "thank you.",
    "thank you",
    "thanks for watching.",
    "you",
    "you.",
    "bye.",
    "bye",
    "mbc",
    "subtitles by",
}


@dataclass
class StitchedAudio:
    wav_bytes: bytes
    sample_rate: int
    channels: int
    duration_s: float
    total_teacher_duration_s: float
    chunk_offsets: list[tuple[int, float, float]]  # (seq, start_s, end_s)


def process_session(session_id: str) -> None:
    """Entry point used by background tasks. Never raises: failures are recorded on the session."""
    db = SessionLocal()
    try:
        _process(db, session_id)
    except Exception as e:  # noqa: BLE001
        log.exception("processing failed for session %s", session_id)
        db.rollback()
        s = db.get(CaptureSession, session_id)
        if s is not None:
            s.status = "failed"
            s.error = f"{type(e).__name__}: {e}"[:500]
            db.commit()
    finally:
        db.close()


def has_speech(text: str, minimum: int = MIN_SPEECH_LETTERS) -> bool:
    """Whisper turns silence/noise into '!' or 'Thank you.'. Too few letters is not a lecture:
    don't let the LLM invent notes from it."""
    return sum(1 for ch in text if ch.isalpha()) >= minimum


def split_text(text: str, limit: int) -> list[str]:
    """Split on sentence boundaries into parts of at most ~limit characters."""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    parts, cur = [], ""
    for sent in sentences:
        while len(sent) > limit:  # a single monster sentence: hard split
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(sent[:limit])
            sent = sent[limit:]
        if cur and len(cur) + len(sent) + 1 > limit:
            parts.append(cur)
            cur = sent
        else:
            cur = f"{cur} {sent}".strip()
    if cur:
        parts.append(cur)
    return parts


def _strip_wav_header(blob: bytes, sample_rate: int, channels: int) -> tuple[bytes, int, int]:
    if len(blob) > 44 and blob[:4] == b"RIFF" and blob[8:12] == b"WAVE":
        ch = struct.unpack_from("<H", blob, 22)[0] or channels
        sr = struct.unpack_from("<I", blob, 24)[0] or sample_rate
        return blob[44:], sr, ch
    return blob, sample_rate, channels


def _pcm_rms(pcm_bytes: bytes, sample_width: int = 2) -> float:
    if not pcm_bytes or len(pcm_bytes) < sample_width:
        return 0.0
    usable = pcm_bytes[: len(pcm_bytes) - (len(pcm_bytes) % sample_width)]
    return float(audioop.rms(usable, sample_width))


def _build_wav_bytes(pcm_bytes: bytes, sample_rate: int, channels: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)  # pcm16
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _filter_segments(segments: list[dict], time_offset_s: float = 0.0) -> list[dict]:
    cleaned: list[dict] = []
    for seg in segments or []:
        text = (seg.get("text") or "").strip()
        if text.lower() in _HALLUCINATION_EXACT:
            continue
        start = round(max(0.0, float(seg.get("start") or 0.0) + time_offset_s), 2)
        end = round(max(start, float(seg.get("end") or start) + time_offset_s), 2)
        cleaned.append({**seg, "start": start, "end": end, "text": text})
    return cleaned


def _stitch_teacher_wav(
    s: CaptureSession,
    *,
    rms_threshold: float = RMS_SILENCE_THRESHOLD,
) -> StitchedAudio | None:
    """Concatenate teacher chunks 0..N-1 into one WAV, skipping silent chunks via RMS gate."""
    storage = get_storage()
    chunks = sorted((c for c in s.chunks if c.track == "teacher" and c.path), key=lambda c: c.seq)
    if not chunks:
        return None
    first_fmt = (chunks[0].fmt or "pcm16").lower()
    if first_fmt not in ("pcm16", "wav"):
        return None

    sample_rate = chunks[0].sample_rate or 16000
    channels = chunks[0].channels or 1
    pcm_parts: list[bytes] = []
    chunk_offsets: list[tuple[int, float, float]] = []
    cursor_bytes = 0
    total_teacher_dur = 0.0

    for c in chunks:
        raw = storage.read(c.path)
        if not raw:
            continue
        pcm, sample_rate, channels = _strip_wav_header(raw, sample_rate, channels)
        bytes_per_sec = max(1, sample_rate * channels * 2)
        chunk_dur = len(pcm) / bytes_per_sec
        total_teacher_dur += chunk_dur

        if _pcm_rms(pcm, 2) < rms_threshold:
            c.text = ""
            c.segments = []
            if c.duration_s is None:
                c.duration_s = round(chunk_dur, 2)
            c.transcribed = True
            c.error = None
            continue

        start_s = cursor_bytes / bytes_per_sec
        pcm_parts.append(pcm)
        cursor_bytes += len(pcm)
        end_s = cursor_bytes / bytes_per_sec
        chunk_offsets.append((c.seq, start_s, end_s))

    if not pcm_parts:
        return StitchedAudio(b"", sample_rate, channels, 0.0, total_teacher_dur, [])

    merged = b"".join(pcm_parts)
    bytes_per_sec = max(1, sample_rate * channels * 2)
    return StitchedAudio(
        wav_bytes=_build_wav_bytes(merged, sample_rate, channels),
        sample_rate=sample_rate,
        channels=channels,
        duration_s=len(merged) / bytes_per_sec,
        total_teacher_duration_s=total_teacher_dur,
        chunk_offsets=chunk_offsets,
    )


# ------------------------------------------------------------------ stage 1: audio
def _transcribe_teacher_stitched(db: Session, s: CaptureSession, base_hint: str | None) -> tuple[bool, int]:
    """Returns (handled_as_stitched, failed_count)."""
    storage, asr, user = get_storage(), get_asr(), s.user
    existing_master_ready = bool(s.raw_audio_ready and s.raw_audio_path)
    stitched = _stitch_teacher_wav(s)
    if stitched is None:
        return False, 0

    if stitched.total_teacher_duration_s > 0 and s.duration_s is None:
        s.duration_s = round(stitched.total_teacher_duration_s, 2)

    # Persist master WAV for frontend playback even if raw chunks are deleted later
    if stitched.wav_bytes:
        master_key = f"u/{user.id}/s/{s.id}/raw_master.wav"
        storage.save(master_key, stitched.wav_bytes)
        s.raw_audio_path = master_key
        s.raw_audio_mime = "audio/wav"
        s.raw_audio_bytes = len(stitched.wav_bytes)
        s.raw_audio_ready = True
        db.commit()
    elif existing_master_ready:
        # Preserve an already-persisted master WAV if chunks were previously pruned
        s.raw_audio_ready = True
        db.commit()

    teacher_chunks = {c.seq: c for c in s.chunks if c.track == "teacher"}

    if not stitched.wav_bytes:
        if not user.keep_audio:
            for c in teacher_chunks.values():
                if c.path:
                    storage.delete(c.path)
                    c.path = None
        db.commit()
        return True, 0

    hint = base_hint if stitched.duration_s >= MIN_HINT_DURATION_S else None

    try:
        t = asr.transcribe(
            stitched.wav_bytes,
            "raw_master.wav",
            "audio/wav",
            language=s.language,
            hint=hint,
        )
        cleaned_segs = _filter_segments(t.segments or [], 0.0)
        by_seq: dict[int, list[dict]] = {seq: [] for seq, _, _ in stitched.chunk_offsets}

        for seg in cleaned_segs:
            mid = (seg["start"] + seg["end"]) / 2.0
            target_seq = stitched.chunk_offsets[-1][0]
            for seq, lo, hi in stitched.chunk_offsets:
                if lo <= mid <= hi:
                    target_seq = seq
                    break
            by_seq[target_seq].append(seg)

        for seq, lo, hi in stitched.chunk_offsets:
            c = teacher_chunks.get(seq)
            if c is None:
                continue
            c_segs = by_seq.get(seq, [])
            c.segments = c_segs
            c.text = " ".join(seg["text"] for seg in c_segs).strip()
            c.detected_language = (t.language or "")[:64] or None
            if c.duration_s is None:
                c.duration_s = round(max(0.0, hi - lo), 2)
            c.transcribed = True
            c.error = None

        if not user.keep_audio:
            for c in teacher_chunks.values():
                if c.path:
                    storage.delete(c.path)
                    c.path = None
        db.commit()
        return True, 0
    except Exception as e:  # noqa: BLE001
        log.warning("stitched transcription failed for session %s: %s", s.id, e)
        for seq, _, _ in stitched.chunk_offsets:
            c = teacher_chunks.get(seq)
            if c is not None:
                c.error = f"{type(e).__name__}: {e}"[:300]
        db.commit()
        return True, len(stitched.chunk_offsets)


def _transcribe_chunks(db: Session, s: CaptureSession) -> int:
    """Returns the number of chunks that failed."""
    asr, storage, user = get_asr(), get_storage(), s.user
    base_hint = None
    if s.subject:
        base_hint = f"{s.subject.name} lecture" + (f" by {s.subject.teacher}" if s.subject.teacher else "")

    stitched_done, failed = _transcribe_teacher_stitched(db, s, base_hint)

    for chunk in sorted(s.chunks, key=lambda c: (c.track or "", c.seq)):
        if chunk.transcribed or not chunk.path:
            continue
        if stitched_done and chunk.track == "teacher":
            continue
        try:
            audio, fname, mime, dur = prepare_for_asr(storage.read(chunk.path), chunk.fmt, chunk.sample_rate, chunk.channels)
            hint = base_hint if chunk.track == "teacher" else "student quietly whispering a question or a reminder"
            t = asr.transcribe(audio, fname, mime, language=s.language, hint=hint)
            cleaned_segs = _filter_segments(t.segments or [], 0.0)
            chunk.segments = cleaned_segs
            chunk.text = " ".join(seg["text"] for seg in cleaned_segs).strip() if cleaned_segs else (t.text or "").strip()
            chunk.detected_language = (t.language or "")[:64] or None
            chunk.duration_s = t.duration_s or dur
            chunk.transcribed = True
            chunk.error = None
            if not user.keep_audio:  # privacy default: raw audio is deleted once it is text
                storage.delete(chunk.path)
                chunk.path = None
        except Exception as e:  # noqa: BLE001
            failed += 1
            chunk.error = f"{type(e).__name__}: {e}"[:300]
            log.warning("chunk %s/%s of session %s failed: %s", chunk.track, chunk.seq, s.id, e)
        db.commit()
    return failed


def build_timeline(s: CaptureSession) -> list[dict]:
    """[{start, end, text}] in seconds from the start of the recording, teacher track only."""
    t, out = 0.0, []
    for c in sorted((c for c in s.chunks if c.track == "teacher"), key=lambda c: c.seq):
        dur = c.duration_s or 0.0
        if c.segments:
            max_end = max((float(seg.get("end") or 0.0) for seg in c.segments), default=0.0)
            already_cumulative = max_end > dur + 0.5
            for seg in c.segments:
                st = float(seg.get("start") if seg.get("start") is not None else 0.0)
                en = float(seg.get("end") if seg.get("end") is not None else dur)
                if seg.get("text"):
                    out.append({
                        "start": st if already_cumulative else t + st,
                        "end": en if already_cumulative else t + en,
                        "text": seg["text"],
                    })
        elif c.text:
            out.append({"start": t, "end": t + dur, "text": c.text.strip()})
        t += dur
    return out


def marks_with_context(s: CaptureSession, timeline: list[dict]) -> list[dict]:
    """Each button press + the lecture text around it (mostly BEFORE the press)."""
    result = []
    for m in s.marks:
        lo, hi = m.offset_s - MARK_LOOKBACK_S, m.offset_s + MARK_LOOKAHEAD_S
        near = [e["text"] for e in timeline if e["end"] >= lo and e["start"] <= hi]
        if not near and timeline:  # no overlap (timestamps drifted): take the closest segment
            near = [min(timeline, key=lambda e: abs((e["start"] + e["end"]) / 2 - m.offset_s))["text"]]
        result.append({"kind": m.kind, "at_s": round(m.offset_s, 1), "label": m.label, "context": " ".join(near)[:1200]})
    return result


# ------------------------------------------------------------------ stage 2: photos
def _read_snapshots(db: Session, s: CaptureSession) -> None:
    llm, storage = get_llm(), get_storage()
    for snap in s.snapshots:
        if snap.ocr_text is not None or not snap.path:
            continue
        try:
            data = storage.read(snap.path)
            out = llm.run(
                "board",
                {"subject": s.subject.name if s.subject else None, "kind_hint": snap.kind},
                BoardOut,
                images=[(data, snap.mime)],
            )
            snap.ocr_text, snap.error = out.text, None
            snap.kind = snap.kind or out.kind  # a hint from the pendant/app ("textbook") beats the model's guess
        except Exception as e:  # noqa: BLE001
            snap.error = f"{type(e).__name__}: {e}"[:300]
            log.warning("snapshot %s failed: %s", snap.id, e)
        db.commit()


def board_photos(s: CaptureSession) -> tuple[list[dict], dict[int, str]]:
    """-> ([{index, kind, text}], {index: snapshot_id}); index is 1-based over photos that have readable text."""
    photos, ids = [], {}
    for snap in s.snapshots:
        if snap.ocr_text and snap.ocr_text.strip():
            idx = len(photos) + 1
            photos.append({"index": idx, "kind": snap.kind or "other", "text": snap.ocr_text.strip()})
            ids[idx] = snap.id
    return photos, ids


def _board_text(photos: list[dict]) -> str:
    return "\n\n".join(
        f"[{'Textbook page' if p['kind'] == 'textbook' else 'Board photo'} {p['index']}] {p['text']}" for p in photos
    )


# ------------------------------------------------------------------ stage 3: notes
def _previous_cards(db: Session, s: CaptureSession, limit: int = 2) -> list[dict]:
    if not s.subject_id:
        return []
    rows = db.execute(
        select(Note.title, Note.summary)
        .join(CaptureSession, CaptureSession.id == Note.session_id)
        .where(
            Note.user_id == s.user_id,
            CaptureSession.subject_id == s.subject_id,
            CaptureSession.id != s.id,
            CaptureSession.started_at < s.started_at,
        )
        .order_by(CaptureSession.started_at.desc())
        .limit(limit)
    ).all()
    return [{"title": t, "summary": sm} for t, sm in rows]


def build_notes(
    s: CaptureSession,
    transcript: str,
    photos: list[dict],
    marks: list[dict],
    student_voice: str,
    previous: list[dict],
) -> NotesOut:
    cfg, llm = get_settings(), get_llm()
    tz = get_tz(s.user.timezone)
    payload: dict = {
        "today": to_local(utcnow(), tz).strftime("%A %Y-%m-%d %H:%M"),
        "timezone": str(tz),
        "output_language": s.user.output_language or "English",
        "subject": s.subject.name if s.subject else None,
        "teacher": s.subject.teacher if s.subject else None,
        "source": s.source,
        "board_photos": photos,
        "marks": marks,
        "student_voice": student_voice,
        "previous": previous,
    }
    if len(transcript) <= cfg.transcript_direct_limit_chars:
        payload["transcript"] = transcript
    else:  # long lecture: summarise each part first, then merge
        parts = split_text(transcript, cfg.transcript_direct_limit_chars)
        payload["parts"] = [
            llm.run("partial", {"part_index": i + 1, "part_count": len(parts), "text": text}, PartialOut).model_dump()
            for i, text in enumerate(parts)
        ]
    return llm.run("notes", payload, NotesOut, max_tokens=8000)


def _create_tasks(db: Session, s: CaptureSession, notes: NotesOut) -> None:
    tz = get_tz(s.user.timezone)
    done_titles = {t.title.lower() for t in db.scalars(select(Task).where(Task.session_id == s.id, Task.done.is_(True)))}
    db.execute(delete(Task).where(Task.session_id == s.id, Task.source == "ai", Task.done.is_(False)))
    seen: set[str] = set()
    for item in notes.action_items:
        title = item.title.strip()[:300]
        key = title.lower()
        if not title or key in seen or key in done_titles:
            continue
        seen.add(key)
        db.add(
            Task(
                user_id=s.user_id,
                session_id=s.id,
                title=title,
                kind=item.kind,
                due_at=parse_due(item.due, tz),
                source="ai",
                evidence=item.evidence[:500],
            )
        )


# ------------------------------------------------------------------ orchestration
def _process(db: Session, session_id: str) -> None:
    s = db.get(CaptureSession, session_id)
    if s is None:
        return
    cfg = get_settings()
    s.status, s.error = "processing", None
    db.commit()

    failed_chunks = _transcribe_chunks(db, s)
    _read_snapshots(db, s)

    teacher = [c.text.strip() for c in sorted(s.chunks, key=lambda c: c.seq) if c.track == "teacher" and c.text and c.text.strip()]
    student = [c.text.strip() for c in sorted(s.chunks, key=lambda c: c.seq) if c.track == "student" and c.text and c.text.strip()]
    transcript = "\n".join(teacher)
    if not has_speech(transcript):
        transcript = ""
    student_voice = " ".join(student)
    if not has_speech(student_voice, MIN_WHISPER_LETTERS):
        student_voice = ""
    photos, snapshot_ids = board_photos(s)
    board_text = _board_text(photos)

    if not transcript and not board_text:
        s.status = "failed"
        s.error = (
            f"{failed_chunks} audio chunk(s) could not be transcribed."
            if failed_chunks
            else "No speech detected in the recording. Check the microphone, distance and volume, then record again."
        )
        db.commit()
        return

    llm = get_llm()
    marks = marks_with_context(s, build_timeline(s))
    notes = build_notes(s, transcript, photos, marks, student_voice, _previous_cards(db, s))

    flags: list[dict] = []
    if transcript:
        try:
            checked = llm.run(
                "errors",
                {"subject": s.subject.name if s.subject else None, "transcript": transcript[: cfg.error_check_limit_chars]},
                ErrorCheckOut,
            )
            flags = [f.model_dump() for f in checked.flags]
        except Exception as e:  # noqa: BLE001 - the error check is a bonus, never fatal
            log.warning("error check failed for %s: %s", s.id, e)

    blocks = []
    for b in notes.concept_blocks:
        d = b.model_dump()
        d["snapshot_ids"] = [snapshot_ids[i] for i in b.board_refs if i in snapshot_ids]
        blocks.append(d)

    note = db.scalar(select(Note).where(Note.session_id == s.id))
    if note is None:
        note = Note(session_id=s.id, user_id=s.user_id)
        db.add(note)
    note.title = notes.title[:200]
    note.language = s.user.output_language or "English"
    note.summary = notes.summary
    note.key_points = notes.key_points
    note.concept_blocks = blocks
    note.action_items = [a.model_dump() for a in notes.action_items]
    note.stressed = notes.stressed
    note.marked_moments = [m.model_dump() for m in notes.marked_moments]
    note.doubts = [d.model_dump() for d in notes.doubts]
    note.revision_topics = notes.revision_topics
    note.glossary = [g.model_dump() for g in notes.glossary]
    note.flags = flags
    note.transcript = transcript
    note.student_voice = student_voice
    note.board_text = board_text
    note.model = getattr(llm, "model", "")[:80]

    _create_tasks(db, s, notes)
    try:  # flashcards are generated from the checked notes; a failure here must not lose the notes
        make_cards_for_session(db, s, notes, flags)
    except Exception as e:  # noqa: BLE001
        log.warning("flashcards failed for %s: %s", s.id, e)

    if not s.title:
        s.title = note.title
    durations = [c.duration_s for c in s.chunks if c.duration_s and c.track == "teacher"]
    if durations:
        s.duration_s = float(sum(durations))
    if s.ended_at is None:  # offline-synced recordings: end = start + audio length, not the sync time
        s.ended_at = s.started_at + timedelta(seconds=s.duration_s) if s.duration_s else utcnow()
    if s.subject_id:
        db.execute(delete(Brief).where(Brief.user_id == s.user_id, Brief.subject_id == s.subject_id))
    s.status = "ready"
    s.error = f"{failed_chunks} audio chunk(s) could not be transcribed; re-process to retry." if failed_chunks else None
    db.commit()