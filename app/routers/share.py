"""1-tap peer notes: a read-only link a classmate can open without an account.

Shared: title, subject, date, summary, key points, concept blocks, stressed points, glossary, revision topics, board text,
and (only if the owner chose it) the board/textbook photos.
NEVER shared: transcript, the student's doubts and whispers, marked moments, error-check flags, tasks, name or email.
"""
import html
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user
from ..models import CaptureSession, Snapshot, User
from ..storage import get_storage
from ..timeutil import get_tz, to_local
from pydantic import BaseModel

router = APIRouter(tags=["peer notes"])


class ShareIn(BaseModel):
    include_images: bool = False


def _urls(request: Request, token: str) -> dict:
    base = str(request.base_url).rstrip("/") + "/api/v1/shared"
    return {"token": token, "json_url": f"{base}/{token}", "view_url": f"{base}/{token}/view"}


@router.post("/sessions/{session_id}/share")
def share_session(session_id: str, request: Request, body: ShareIn | None = None, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    """Create (or update) the share link. Send `view_url` to a classmate: it is a normal web page."""
    s = db.get(CaptureSession, session_id)
    if not s or s.user_id != user.id:
        raise HTTPException(404, "Session not found")
    if s.status != "ready" or not s.note:
        raise HTTPException(409, "Notes are not ready yet")
    if not s.share_token:
        s.share_token = secrets.token_urlsafe(24)
    s.share_include_images = bool(body and body.include_images)
    db.commit()
    return {**_urls(request, s.share_token), "include_images": s.share_include_images}


@router.delete("/sessions/{session_id}/share", status_code=204)
def unshare_session(session_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = db.get(CaptureSession, session_id)
    if not s or s.user_id != user.id:
        raise HTTPException(404, "Session not found")
    s.share_token = None
    s.share_include_images = False
    db.commit()


def _shared(db: Session, token: str) -> CaptureSession:
    s = db.scalar(select(CaptureSession).where(CaptureSession.share_token == token))
    if not s or not s.note:
        raise HTTPException(404, "This link does not exist or was turned off")
    return s


def _public(s: CaptureSession, base: str) -> dict:
    n = s.note
    tz = get_tz(s.user.timezone)
    images = {sn.id: f"{base}/{s.share_token}/images/{sn.id}" for sn in s.snapshots if sn.path} if s.share_include_images else {}
    blocks = []
    for b in n.concept_blocks:
        blocks.append({k: v for k, v in b.items() if k not in ("snapshot_ids", "board_refs")}
                      | {"images": [images[i] for i in b.get("snapshot_ids", []) if i in images]})
    return {
        "title": n.title,
        "subject": s.subject.name if s.subject else None,
        "date": to_local(s.started_at, tz).strftime("%Y-%m-%d"),
        "summary": n.summary,
        "key_points": n.key_points,
        "concept_blocks": blocks,
        "stressed": n.stressed,
        "glossary": n.glossary,
        "revision_topics": n.revision_topics,
        "board_text": n.board_text,
        "shared_by": "a KognitPod student",
        "language": n.language or "English",
    }


@router.get("/shared/{token}")
def shared_json(token: str, request: Request, db: Session = Depends(get_db)):
    s = _shared(db, token)
    return _public(s, str(request.base_url).rstrip("/") + "/api/v1/shared")


@router.get("/shared/{token}/images/{snapshot_id}")
def shared_image(token: str, snapshot_id: str, db: Session = Depends(get_db)):
    s = _shared(db, token)
    snap = db.get(Snapshot, snapshot_id)
    if not s.share_include_images or not snap or snap.session_id != s.id or not snap.path:
        raise HTTPException(404, "Not found")
    return Response(get_storage().read(snap.path), media_type=snap.mime, headers={"Cache-Control": "private, max-age=3600"})


_CSS = (
    "body{font:16px/1.55 system-ui,sans-serif;max-width:720px;margin:0 auto;padding:20px 16px;color:#1c1c1e;background:#fff}"
    "h1{font-size:1.6rem;margin:.2em 0}h2{font-size:1.1rem;margin:1.6em 0 .4em;border-bottom:1px solid #ddd;padding-bottom:.2em}"
    ".meta{color:#6b6b70;font-size:.9rem}.block{background:#f6f6f8;border-radius:10px;padding:12px 14px;margin:10px 0}"
    ".block h3{margin:0 0 .3em;font-size:1rem}.star{color:#b45309;font-weight:600}img{max-width:100%;border-radius:8px;margin-top:8px}"
    "pre{white-space:pre-wrap;background:#f6f6f8;border-radius:8px;padding:10px;font:14px/1.4 ui-monospace,monospace}"
    "footer{margin-top:2.5em;color:#6b6b70;font-size:.85rem}"
    "@media(prefers-color-scheme:dark){body{background:#141416;color:#eee}.block,pre{background:#222226}h2{border-color:#333}}"
)


_UI = {
    "english": ("en", {
        "notes": "Class notes", "shared_by": "shared by a KognitPod student", "key": "Key points",
        "stressed": "The teacher stressed", "concepts": "Concepts", "figure": "Figure", "glossary": "Glossary",
        "revise": "Revise before the next class",
        "footer": "Notes made with KognitPod. AI-generated: check important facts against your textbook.",
    }),
    "tamil": ("ta", {
        "notes": "வகுப்புக் குறிப்புகள்", "shared_by": "KognitPod மாணவர் பகிர்ந்தது", "key": "முக்கிய குறிப்புகள்",
        "stressed": "ஆசிரியர் வலியுறுத்தியவை", "concepts": "கருத்துகள்", "figure": "படம்", "glossary": "சொற்களஞ்சியம்",
        "revise": "அடுத்த வகுப்புக்கு முன் மீள்பார்வை செய்யவும்",
        "footer": "KognitPod மூலம் உருவாக்கப்பட்ட குறிப்புகள். AI உருவாக்கியது: முக்கியமான தகவல்களை பாடப்புத்தகத்துடன் சரிபார்க்கவும்.",
    }),
    "hindi": ("hi", {
        "notes": "कक्षा के नोट्स", "shared_by": "KognitPod के एक छात्र द्वारा साझा", "key": "मुख्य बिंदु",
        "stressed": "शिक्षक ने इन पर ज़ोर दिया", "concepts": "अवधारणाएँ", "figure": "चित्र", "glossary": "शब्दावली",
        "revise": "अगली कक्षा से पहले दोहराएँ",
        "footer": "KognitPod से बनाए गए नोट्स। AI द्वारा तैयार: महत्वपूर्ण तथ्यों को अपनी पाठ्यपुस्तक से जाँच लें।",
    }),
}


@router.get("/shared/{token}/view")
def shared_view(token: str, request: Request, db: Session = Depends(get_db)):
    s = _shared(db, token)
    d = _public(s, str(request.base_url).rstrip("/") + "/api/v1/shared")
    e = html.escape
    code, t = _UI.get((d["language"] or "").strip().lower(), _UI["english"])  # unknown language -> English labels
    title = d["title"] or t["notes"]
    out = [f"<h1>{e(title)}</h1>",
           f"<p class='meta'>{e(d['subject'] or '')} · {e(d['date'])} · {e(t['shared_by'])}</p>",
           f"<p>{e(d['summary'])}</p>"]
    if d["key_points"]:
        out.append(f"<h2>{e(t['key'])}</h2><ul>" + "".join(f"<li>{e(str(k))}</li>" for k in d["key_points"]) + "</ul>")
    if d["stressed"]:
        out.append(f"<h2>{e(t['stressed'])}</h2><ul>" + "".join(f"<li class='star'>{e(str(k))}</li>" for k in d["stressed"]) + "</ul>")
    if d["concept_blocks"]:
        out.append(f"<h2>{e(t['concepts'])}</h2>")
        for b in d["concept_blocks"]:
            out.append(f"<div class='block'><h3>{e(b.get('title', ''))}{' ★' if b.get('stressed') else ''}</h3><p>{e(b.get('explanation', ''))}</p>")
            for f in b.get("formulas", []):
                out.append(f"<pre>{e(str(f))}</pre>")
            if b.get("diagram"):
                out.append(f"<p class='meta'>{e(t['figure'])}: {e(b['diagram'])}</p>")
            for url in b.get("images", []):
                out.append(f"<img src='{e(url, quote=True)}' alt='board or textbook photo'>")
            out.append("</div>")
    if d["glossary"]:
        out.append(f"<h2>{e(t['glossary'])}</h2><ul>" + "".join(f"<li><b>{e(g.get('term', ''))}</b>: {e(g.get('definition', ''))}</li>" for g in d["glossary"]) + "</ul>")
    if d["revision_topics"]:
        out.append(f"<h2>{e(t['revise'])}</h2><ul>" + "".join(f"<li>{e(str(k))}</li>" for k in d["revision_topics"]) + "</ul>")
    out.append(f"<footer>{e(t['footer'])}</footer>")
    page = f"<!doctype html><html lang='{code}'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>" \
           f"<meta name='robots' content='noindex'><title>{e(title)}</title><style>{_CSS}</style></head><body>{''.join(out)}</body></html>"
    return Response(page, media_type="text/html; charset=utf-8", headers={
        "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'",
        "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex", "X-Content-Type-Options": "nosniff"})
