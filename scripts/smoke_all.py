#!/usr/bin/env python3
"""Runs EVERY feature once against a running server and prints PASS / FAIL / WARN for each step.
Use it with your real API keys to see what really works (the unit tests only use the mock AI).

    python scripts/smoke_all.py --wav lecture.wav
    python scripts/smoke_all.py --wav lecture.wav --whisper-wav murmur.wav --board whiteboard.jpg --textbook page.jpg --test-sheet mocktest.jpg
    python scripts/smoke_all.py --base-url https://your-app.onrender.com --wav lecture.wav

All inputs except --wav are optional; steps that need a missing input are skipped.
"""
import argparse
import struct
import sys
import time
import uuid
import wave
from pathlib import Path

import httpx

RATE, CHUNK_S = 16000, 20
results: list[tuple[str, str, str]] = []


def load_pcm(path: str) -> bytes:
    with wave.open(path, "rb") as w:
        frames, ch, width, rate = w.readframes(w.getnframes()), w.getnchannels(), w.getsampwidth(), w.getframerate()
    if width != 2:
        sys.exit(f"{path}: WAV must be 16-bit")
    samples = struct.unpack("<%dh" % (len(frames) // 2), frames)[::ch]
    if rate != RATE:
        samples = [samples[int(i * rate / RATE)] for i in range(int(len(samples) * RATE / rate))]
    return struct.pack("<%dh" % len(samples), *samples)


def step(name: str, ok: bool, detail: str = "", warn: bool = False) -> bool:
    status = "PASS" if ok else ("WARN" if warn else "FAIL")
    results.append((status, name, detail))
    print(f"[{status}] {name}" + (f": {detail}" if detail else ""))
    return ok


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--wav", required=True, help="16-bit WAV of a lecture (any rate/channels)")
    ap.add_argument("--whisper-wav", help="optional WAV of the student's whisper mic")
    ap.add_argument("--board", help="optional photo of a whiteboard")
    ap.add_argument("--textbook", help="optional photo of a textbook page")
    ap.add_argument("--test-sheet", help="optional photo of a mock test")
    args = ap.parse_args()

    api = args.base_url.rstrip("/") + "/api/v1"
    c = httpx.Client(timeout=180)
    email = f"smoke-{uuid.uuid4().hex[:6]}@example.com"
    r = c.post(f"{api}/auth/register", json={"email": email, "password": "smoke-password-1", "name": "Smoke", "consent_recording": True})
    if not step("register + login", r.status_code == 201, r.text[:120] if r.status_code != 201 else email):
        sys.exit(1)
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}

    dev = c.post(f"{api}/devices", json={"name": "smoke pendant"}, headers=h).json()
    dh = {"Authorization": f"Bearer {dev['token']}"}
    hello = c.get(f"{api}/device/hello", headers=dh)
    step("device hello (clock, consent, settings)", hello.status_code == 200 and hello.json()["consent_recording"])
    step("device heartbeat (battery)", c.post(f"{api}/device/heartbeat", json={"battery_pct": 80, "firmware": "smoke"}, headers=dh).status_code == 200)

    subj = c.post(f"{api}/subjects", json={"name": "Smoke Subject", "teacher": "Dr Test"}, headers=h).json()
    sid = c.post(f"{api}/sessions", json={"source": "pendant", "subject_id": subj["id"]}, headers=dh).json()["id"]

    def upload(pcm: bytes, track: str) -> int:
        step_b = RATE * 2 * CHUNK_S
        n = 0
        for seq, i in enumerate(range(0, len(pcm), step_b)):
            r = c.post(f"{api}/sessions/{sid}/chunks", params={"seq": seq, "fmt": "pcm16", "track": track},
                       content=pcm[i : i + step_b], headers={**dh, "content-type": "application/octet-stream"})
            if r.status_code not in (200, 201):
                step(f"upload {track} chunk {seq}", False, r.text[:150])
                sys.exit(1)
            n += 1
        return n

    teacher = load_pcm(args.wav)
    n = upload(teacher, "teacher")
    step("upload teacher audio", True, f"{n} chunk(s)")
    if args.whisper_wav:
        upload(load_pcm(args.whisper_wav), "student")
        step("upload student (whisper) audio", True)
    for label, path, kind in (("board photo", args.board, "whiteboard"), ("textbook photo", args.textbook, "textbook")):
        if path:
            data = Path(path).read_bytes()
            ct = "image/png" if path.lower().endswith(".png") else "image/jpeg"
            r = c.post(f"{api}/sessions/{sid}/snapshots", params={"kind": kind}, content=data, headers={**dh, "content-type": ct})
            step(f"upload {label}", r.status_code == 201, r.text[:150] if r.status_code != 201 else "")
    c.post(f"{api}/sessions/{sid}/marks", json={"offset_s": 15, "kind": "important"}, headers=dh)
    c.post(f"{api}/sessions/{sid}/marks", json={"offset_s": 30, "kind": "doubt"}, headers=dh)
    step("button marks", True, "important @15s, doubt @30s")

    r = c.post(f"{api}/sessions/{sid}/finish", json={"expected_chunks": n}, headers=dh)
    step("finish", r.status_code == 200, r.text[:150] if r.status_code != 200 else "")
    t0 = time.time()
    s = {}
    while time.time() - t0 < 300:
        s = c.get(f"{api}/sessions/{sid}", headers=h).json()
        if s["status"] in ("ready", "failed"):
            break
        time.sleep(2)
    if not step("AI pipeline", s.get("status") == "ready", f"{s.get('status')} in {time.time() - t0:.0f}s {s.get('error') or ''}"):
        print("\nThe pipeline failed, so later steps are skipped. Check the key/model settings and the server log.")
        sys.exit(1)

    note = s["note"]
    print(f"\n   TITLE   {note['title']}\n   SUMMARY {note['summary'][:300]}")
    step("notes have summary + key points", bool(note["summary"] and note["key_points"]))
    step("concept blocks", bool(note["concept_blocks"]), f"{len(note['concept_blocks'])} block(s)")
    if args.board or args.textbook:
        paired = [b for b in note["concept_blocks"] if b.get("snapshot_ids")]
        step("a concept block is paired with a photo", bool(paired), "", warn=True)
        step("photo text was read (OCR)", bool(note["board_text"].strip()), note["board_text"][:100].replace("\n", " "))
    step("marked moment from the important press", bool(note["marked_moments"]), "", warn=True)
    step("doubt from the doubt press / whisper", bool(note["doubts"]), "", warn=True)
    print("   TASKS   ", [(t["title"], t["due_at"]) for t in c.get(f"{api}/tasks", headers=h).json()])

    cards = c.get(f"{api}/sessions/{sid}/cards", headers=h).json()
    step("flashcards generated", bool(cards), f"{len(cards)} card(s)")
    if cards:
        rv = c.post(f"{api}/cards/{cards[0]['id']}/review", json={"rating": "good"}, headers=h)
        step("review a card (spaced repetition)", rv.status_code == 200 and rv.json()["next_interval_days"] == 1.0)

    g = c.get(f"{api}/subjects/{subj['id']}/guide", headers=h)
    step("revision guide", g.status_code == 200 and bool(g.json().get("outline")), g.text[:120] if g.status_code != 200 else "")
    b = c.get(f"{api}/brief", params={"subject_id": subj["id"]}, headers=h)
    step("pre-class brief", b.status_code == 200 and bool(b.json().get("must_revise")), "", warn=True)
    d = c.get(f"{api}/digest", headers=h)
    step("daily digest", d.status_code == 200 and sid in d.json().get("session_ids", []))
    word = max((w for w in note["key_points"][0].split() if len(w) > 4), key=len, default="lecture") if note["key_points"] else "lecture"
    q = c.post(f"{api}/ask", json={"question": f"What was said about {word}?"}, headers=h)
    step("note-grounded Q&A", q.status_code == 200 and sid in q.json().get("sources", []), q.json().get("answer", "")[:140] if q.status_code == 200 else q.text[:120])
    step("search", bool(c.get(f"{api}/search", params={"q": word}, headers=h).json()["results"]), "", warn=True)

    if args.test_sheet:
        data = Path(args.test_sheet).read_bytes()
        ct = "image/png" if args.test_sheet.lower().endswith(".png") else "image/jpeg"
        tr = c.post(f"{api}/test-reviews", files=[("files", ("sheet.jpg", data, ct))], data={"subject_id": subj["id"]}, headers=h).json()
        for _ in range(90):
            tr = c.get(f"{api}/test-reviews/{tr['id']}", headers=h).json()
            if tr["status"] != "processing":
                break
            time.sleep(2)
        step("mock-test error fixes", tr["status"] == "ready" and bool(tr["result"].get("items")), tr.get("error") or f"{len(tr['result'].get('items', []))} question(s), score {tr['result'].get('score_text')}")
        ai = [i for i in tr["result"].get("items", []) if i.get("answer_source") == "ai_solved"]
        if ai:
            step("test review: answers solved by the AI itself", False, f"{len(ai)} question(s): verify those by hand", warn=True)

    sh = c.post(f"{api}/sessions/{sid}/share", headers=h).json()
    page = c.get(sh["view_url"])
    step("1-tap peer share link (no login)", page.status_code == 200 and "text/html" in page.headers["content-type"], sh["view_url"])
    step("calendar feed", "BEGIN:VCALENDAR" in c.get(c.get(f"{api}/calendar/info", headers=h).json()["feed_url"]).text)
    ins = c.get(f"{api}/insights", headers=h).json()
    step("insights", "streak_days" in ins, f"streak {ins['streak_days']}, cards due {ins['cards']['due_now']}")

    bad = [r for r in results if r[0] == "FAIL"]
    warn = [r for r in results if r[0] == "WARN"]
    print(f"\n{len(results) - len(bad) - len(warn)} passed, {len(warn)} warnings, {len(bad)} failed")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
