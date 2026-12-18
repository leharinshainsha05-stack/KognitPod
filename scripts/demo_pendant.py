#!/usr/bin/env python3
"""Pretends to be a KognitPod pendant, end to end, against a running server.

    python scripts/demo_pendant.py                       # synthetic audio, server on localhost:8000
    python scripts/demo_pendant.py --wav lecture.wav     # real 16-bit mono 16 kHz WAV (or any WAV: it is resampled naively)
    python scripts/demo_pendant.py --adpcm               # upload as IMA ADPCM like the real firmware will
    python scripts/demo_pendant.py --base-url https://kognitpod.onrender.com
"""
import argparse
import math
import struct
import sys
import time
import uuid
import wave
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.audio import ima_adpcm_encode  # noqa: E402  (same encoder the firmware mirrors)

CHUNK_SECONDS = 10
RATE = 16000


def load_pcm(path: str | None) -> bytes:
    if not path:  # 25 s of a wobbling tone: enough for 3 chunks
        return b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * (220 + 40 * math.sin(i / 4000)) * i / RATE))) for i in range(RATE * 25))
    with wave.open(path, "rb") as w:
        frames, ch, width, rate = w.readframes(w.getnframes()), w.getnchannels(), w.getsampwidth(), w.getframerate()
    if width != 2:
        sys.exit("WAV must be 16-bit")
    samples = struct.unpack("<%dh" % (len(frames) // 2), frames)
    samples = samples[::ch]  # first channel only
    if rate != RATE:  # naive nearest-neighbour resample; fine for a demo
        samples = [samples[int(i * rate / RATE)] for i in range(int(len(samples) * RATE / rate))]
    return struct.pack("<%dh" % len(samples), *samples)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--wav")
    ap.add_argument("--adpcm", action="store_true")
    ap.add_argument("--email")
    ap.add_argument("--password", default="demo-password-123")
    args = ap.parse_args()

    api = args.base_url.rstrip("/") + "/api/v1"
    c = httpx.Client(timeout=120)

    email = args.email or f"demo-{uuid.uuid4().hex[:6]}@example.com"
    r = c.post(f"{api}/auth/register", json={"email": email, "password": args.password, "name": "Demo Student", "consent_recording": True})
    if r.status_code == 409:
        r = c.post(f"{api}/auth/login", json={"email": email, "password": args.password})
    r.raise_for_status()
    user_h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    print(f"user      {email}")

    dev = c.post(f"{api}/devices", json={"name": "Demo pendant"}, headers=user_h).json()
    dev_h = {"Authorization": f"Bearer {dev['token']}"}
    print(f"device    {dev['id']}  (token {dev['token'][:10]}...)")

    sid = c.post(f"{api}/sessions", json={"source": "pendant"}, headers=dev_h).json()["id"]
    print(f"session   {sid}")

    pcm = load_pcm(args.wav)
    step = RATE * 2 * CHUNK_SECONDS
    chunks = [pcm[i : i + step] for i in range(0, len(pcm), step)]
    for seq, raw in enumerate(chunks):
        body, fmt = (ima_adpcm_encode(raw), "ima_adpcm") if args.adpcm else (raw, "pcm16")
        for attempt in range(3):  # what the firmware does: retry until 200/201
            r = c.post(f"{api}/sessions/{sid}/chunks", params={"seq": seq, "fmt": fmt, "sample_rate": RATE}, content=body,
                       headers={**dev_h, "content-type": "application/octet-stream"})
            if r.status_code in (200, 201):
                break
            time.sleep(2**attempt)
        r.raise_for_status()
        print(f"chunk {seq}   {len(body):>8} bytes  {fmt:<9} -> {r.json()['status']}")

    r = c.post(f"{api}/sessions/{sid}/finish", json={"expected_chunks": len(chunks)}, headers=dev_h)
    r.raise_for_status()
    print("finished  waiting for the AI pipeline...")

    for _ in range(120):
        s = c.get(f"{api}/sessions/{sid}", headers=user_h).json()
        if s["status"] in ("ready", "failed"):
            break
        time.sleep(1)
    print(f"status    {s['status']}" + (f"  ({s['error']})" if s.get("error") else ""))
    if s["status"] == "ready":
        n = s["note"]
        print(f"\nTITLE     {n['title']}\nSUMMARY   {n['summary']}")
        for k in n["key_points"][:5]:
            print(f"  - {k}")
        for t in c.get(f"{api}/tasks", headers=user_h).json():
            print(f"TASK       {t['title']}  (due {t['due_at'] or 'no date'})")
        print("FEED      ", c.get(f"{api}/calendar/info", headers=user_h).json()["feed_url"])


if __name__ == "__main__":
    main()
