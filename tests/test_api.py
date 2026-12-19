import json
import math
import os
import struct

from app.audio import ima_adpcm_decode, ima_adpcm_encode
from app.config import get_settings
from app.providers import set_providers
from app.providers.llm import LLMClient
from tests.conftest import PCM, FakeASR, FlakyASR, upload_chunks, wait_for_status

API = "/api/v1"

LECTURE_1 = "Today we studied binary trees. Important: remember the inorder traversal visits left, root, right."
LECTURE_2 = "Submit the assignment on tree traversals by 2026-12-22. The exam will cover heaps. FLAGME"


def run_lecture(client, user, texts=(LECTURE_1, LECTURE_2), subject_id=None, **session_kw):
    set_providers(asr=FakeASR(texts))
    body = {"source": "phone", **session_kw}
    if subject_id:
        body["subject_id"] = subject_id
    s = user.post(f"{API}/sessions", json=body).json()
    upload_chunks(client, user.h, s["id"], n=len(texts))
    r = user.post(f"{API}/sessions/{s['id']}/finish")
    assert r.status_code == 200, r.text
    return wait_for_status(user, s["id"])


# ---------------------------------------------------------------- auth & devices
def test_auth_flow(client, make_user):
    u = make_user()
    r = client.post(f"{API}/auth/register", json={"email": "dup@example.com", "password": "longenough1"})
    assert r.status_code == 201
    assert client.post(f"{API}/auth/register", json={"email": "DUP@example.com", "password": "longenough1"}).status_code == 409
    assert client.post(f"{API}/auth/login", json={"email": "dup@example.com", "password": "longenough1"}).status_code == 200
    assert client.post(f"{API}/auth/login", json={"email": "dup@example.com", "password": "nope-nope"}).status_code == 401
    assert client.post(f"{API}/auth/login", json={"email": "ghost@example.com", "password": "nope-nope"}).status_code == 401
    assert client.get(f"{API}/me").status_code == 401
    assert u.get(f"{API}/me").json()["timezone"] == "Asia/Kolkata"
    assert u.patch(f"{API}/me", json={"timezone": "Mars/Olympus"}).status_code == 422
    assert client.post(f"{API}/auth/register", json={"email": "bad", "password": "longenough1"}).status_code == 422
    assert client.post(f"{API}/auth/register", json={"email": "x@example.com", "password": "short"}).status_code == 422


def test_device_token_scope(client, user):
    dev = user.post(f"{API}/devices", json={"name": "My pendant"}).json()
    assert dev["token"].startswith("kpd_")
    dh = {"Authorization": f"Bearer {dev['token']}"}
    # a device can start a session and upload...
    s = client.post(f"{API}/sessions", json={"source": "pendant"}, headers=dh)
    assert s.status_code == 201
    # ...but cannot read anything back
    assert client.get(f"{API}/sessions", headers=dh).status_code == 403
    assert client.get(f"{API}/me", headers=dh).status_code == 403
    assert client.get(f"{API}/devices", headers={"Authorization": "Bearer kpd_wrong"}).status_code == 401
    assert user.get(f"{API}/devices").json()[0]["last_seen_at"] is not None
    # revoke: token dies immediately
    assert user.delete(f"{API}/devices/{dev['id']}").status_code == 204
    assert client.post(f"{API}/sessions", json={}, headers=dh).status_code == 401


def test_consent_required(client, make_user):
    u = make_user(consent=False)
    r = u.post(f"{API}/sessions", json={})
    assert r.status_code == 403 and "consent" in r.json()["detail"].lower()
    u.patch(f"{API}/me", json={"consent_recording": True})
    assert u.post(f"{API}/sessions", json={}).status_code == 201


# ---------------------------------------------------------------- core pipeline
def test_full_pipeline_and_privacy_defaults(client, user):
    done = run_lecture(client, user)
    assert done["status"] == "ready", done
    assert done["duration_s"] == 60.0
    note = user.get(f"{API}/sessions/{done['id']}/note").json()
    assert "binary trees" in note["transcript"]
    assert note["summary"] and note["key_points"]
    assert any("inorder" in s for s in note["stressed"])
    assert note["flags"] and note["flags"][0]["quote"] == "FLAGME"
    assert any(a["due"] == "2026-12-22" for a in note["action_items"])
    assert done["title"]  # filled from notes

    tasks = user.get(f"{API}/tasks").json()
    due = [t for t in tasks if t["due_at"]]
    assert due and due[0]["due_at"] == "2026-12-22T03:30:00Z"  # 09:00 IST
    assert all(t["source"] == "ai" for t in tasks)

    # raw audio is deleted after transcription by default
    leftover = [f for _, _, fs in os.walk(get_settings().data_dir) for f in fs if f.startswith("chunk_")]
    assert leftover == []


def test_keep_audio_opt_in(client, make_user):
    u = make_user(keep_audio=True)
    run_lecture(client, u)
    leftover = [f for _, _, fs in os.walk(get_settings().data_dir) for f in fs if f.startswith("chunk_")]
    assert len(leftover) >= 2


def test_chunk_idempotency_and_checksum(client, user):
    s = user.post(f"{API}/sessions", json={}).json()
    url = f"{API}/sessions/{s['id']}/chunks"
    h = {**user.h, "content-type": "application/octet-stream"}
    assert client.post(url, params={"seq": 0, "fmt": "pcm16"}, content=PCM, headers=h).status_code == 201
    dup = client.post(url, params={"seq": 0, "fmt": "pcm16"}, content=PCM, headers=h)
    assert dup.status_code == 200 and dup.json()["status"] == "duplicate"
    assert client.post(url, params={"seq": 0, "fmt": "pcm16"}, content=PCM + b"\x00\x00", headers=h).status_code == 409
    assert client.post(url, params={"seq": 1, "fmt": "pcm16"}, content=PCM, headers={**h, "x-content-sha256": "0" * 64}).status_code == 422
    assert client.post(url, params={"seq": 1, "fmt": "pcm16"}, content=b"\x00", headers=h).status_code == 400  # odd length
    assert client.post(url, params={"seq": 1}, content=PCM, headers=h).status_code == 415  # unknown format
    assert client.post(url, params={"seq": 1, "fmt": "wav"}, content=b"", headers=h).status_code == 400
    # content-type can stand in for fmt
    r = client.post(url, params={"seq": 1}, content=b"RIFFfake", headers={**user.h, "content-type": "audio/wav"})
    assert r.status_code == 201


def test_finish_reports_missing_chunks_and_is_idempotent(client, user):
    set_providers(asr=FakeASR([LECTURE_1]))
    s = user.post(f"{API}/sessions", json={}).json()
    assert user.post(f"{API}/sessions/{s['id']}/finish").status_code == 400  # empty
    h = {**user.h, "content-type": "application/octet-stream"}
    for seq in (0, 2):  # chunk 1 never arrived
        client.post(f"{API}/sessions/{s['id']}/chunks", params={"seq": seq, "fmt": "pcm16"}, content=PCM, headers=h)
    r = user.post(f"{API}/sessions/{s['id']}/finish", json={"expected_chunks": 3})
    assert r.status_code == 409 and r.json()["detail"]["missing"] == [1]
    client.post(f"{API}/sessions/{s['id']}/chunks", params={"seq": 1, "fmt": "pcm16"}, content=PCM, headers=h)
    assert user.post(f"{API}/sessions/{s['id']}/finish", json={"expected_chunks": 3}).status_code == 200
    done = wait_for_status(user, s["id"])
    assert done["status"] == "ready"
    again = user.post(f"{API}/sessions/{s['id']}/finish")  # idempotent
    assert again.status_code == 200 and again.json()["status"] == "ready"
    late = client.post(f"{API}/sessions/{s['id']}/chunks", params={"seq": 9, "fmt": "pcm16"}, content=PCM, headers=h)
    assert late.status_code == 409


def test_adpcm_roundtrip_and_upload(client, user):
    pcm = b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / 16000))) for i in range(3200))
    decoded = ima_adpcm_decode(ima_adpcm_encode(pcm))
    a = struct.unpack("<3200h", pcm)
    b = struct.unpack("<3200h", decoded)
    err = sum(abs(x - y) for x, y in zip(a, b)) / len(a)
    assert err < 600  # ~5% of full scale on a loud sine: normal for 4-bit ADPCM
    assert len(ima_adpcm_encode(pcm)) == len(pcm) // 4

    set_providers(asr=FakeASR(["Binary trees are important. Remember them."]))
    s = user.post(f"{API}/sessions", json={}).json()
    r = client.post(
        f"{API}/sessions/{s['id']}/chunks",
        params={"seq": 0, "fmt": "ima_adpcm", "sample_rate": 16000},
        content=ima_adpcm_encode(pcm),
        headers={**user.h, "content-type": "application/octet-stream"},
    )
    assert r.status_code == 201
    user.post(f"{API}/sessions/{s['id']}/finish")
    assert wait_for_status(user, s["id"])["status"] == "ready"


def test_asr_failure_then_retry(client, user):
    asr = FlakyASR([LECTURE_1], fail_times=1)
    set_providers(asr=asr)
    s = user.post(f"{API}/sessions", json={}).json()
    upload_chunks(client, user.h, s["id"], n=1)
    user.post(f"{API}/sessions/{s['id']}/finish")
    failed = wait_for_status(user, s["id"])
    assert failed["status"] == "failed" and "could not be transcribed" in failed["error"]
    assert failed["chunks_failed"] == 1
    # audio was kept because it was never transcribed, so a retry works
    assert user.post(f"{API}/sessions/{s['id']}/reprocess").status_code == 200
    ok = wait_for_status(user, s["id"])
    assert ok["status"] == "ready" and ok["note"]["summary"]


def test_long_lecture_map_reduce(client, user, monkeypatch):
    monkeypatch.setattr(get_settings(), "transcript_direct_limit_chars", 60)
    calls = []

    class Spy:
        name, model = "spy", "spy"

        def __init__(self):
            from app.providers.mock import MockLLM

            self.inner = MockLLM()

        def run_task(self, task, payload):
            calls.append(task)
            return self.inner.run_task(task, payload)

    set_providers(llm=Spy())
    done = run_lecture(client, user, texts=(LECTURE_1, LECTURE_2))
    assert done["status"] == "ready"
    assert calls.count("partial") >= 2 and "notes" in calls
    note = user.get(f"{API}/sessions/{done['id']}/note").json()
    assert any(a["due"] == "2026-12-22" for a in note["action_items"])  # survived the map-reduce


def test_snapshot_only_session_reads_board(client, user):
    s = user.post(f"{API}/sessions", json={"source": "pendant"}).json()
    jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 64
    r = client.post(f"{API}/sessions/{s['id']}/snapshots", content=jpeg, headers={**user.h, "content-type": "image/jpeg"})
    assert r.status_code == 201
    dup = client.post(f"{API}/sessions/{s['id']}/snapshots", content=jpeg, headers=user.h)
    assert dup.json()["id"] == r.json()["id"]  # retry-safe
    assert client.post(f"{API}/sessions/{s['id']}/snapshots", content=b"not an image", headers=user.h).status_code == 415
    user.post(f"{API}/sessions/{s['id']}/finish")
    done = wait_for_status(user, s["id"])
    assert done["status"] == "ready"
    assert "mock board text" in done["note"]["board_text"]
    img = user.get(f"{API}/sessions/{s['id']}/snapshots/{r.json()['id']}/image")
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"


def test_websocket_stream(client, user):
    set_providers(asr=FakeASR([LECTURE_1]))
    s = user.post(f"{API}/sessions", json={"source": "desktop"}).json()
    with client.websocket_connect(f"{API}/ws/sessions/{s['id']}?token={user.token}&fmt=pcm16") as ws:
        ws.send_bytes(PCM)
        assert ws.receive_json() == {"type": "ack", "seq": 0, "status": "stored"}
        ws.send_bytes(PCM + b"\x00\x00")
        assert ws.receive_json()["seq"] == 1
        ws.send_text(json.dumps({"type": "finish"}))
        assert ws.receive_json()["type"] == "finished"
    assert wait_for_status(user, s["id"])["status"] == "ready"
    # bad token is refused
    import pytest
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"{API}/ws/sessions/{s['id']}?token=nope"):
            pass


def test_delete_session_removes_everything(client, user):
    done = run_lecture(client, user)
    assert len(user.get(f"{API}/tasks").json()) > 0
    assert user.delete(f"{API}/sessions/{done['id']}").status_code == 204
    assert user.get(f"{API}/sessions/{done['id']}").status_code == 404
    assert user.get(f"{API}/tasks").json() == []  # AI tasks derived from it are gone too


# ---------------------------------------------------------------- isolation
def test_users_cannot_see_each_other(client, make_user):
    a, b = make_user(), make_user()
    done = run_lecture(client, a)
    sid = done["id"]
    assert b.get(f"{API}/sessions/{sid}").status_code == 404
    assert b.get(f"{API}/sessions/{sid}/note").status_code == 404
    assert b.delete(f"{API}/sessions/{sid}").status_code == 404
    assert b.get(f"{API}/sessions").json() == []
    assert b.get(f"{API}/tasks").json() == []
    assert b.get(f"{API}/search", params={"q": "binary"}).json()["results"] == []
    h = {**b.h, "content-type": "application/octet-stream"}
    assert client.post(f"{API}/sessions/{sid}/chunks", params={"seq": 5, "fmt": "pcm16"}, content=PCM, headers=h).status_code == 404
    subj = a.post(f"{API}/subjects", json={"name": "DSA"}).json()
    assert b.post(f"{API}/sessions", json={"subject_id": subj["id"]}).status_code == 404
    assert b.get(f"{API}/brief", params={"subject_id": subj["id"]}).status_code == 404


# ---------------------------------------------------------------- timetable, briefs, digest
def test_timetable_autolinks_session_and_brief(client, user):
    subj = user.post(f"{API}/subjects", json={"name": "Data Structures", "teacher": "Sugan"}).json()
    slot = user.post(
        f"{API}/timetable/slots",
        json={"subject_id": subj["id"], "weekday": 0, "start_time": "10:00", "end_time": "11:00", "room": "B204"},
    )
    assert slot.status_code == 201
    assert user.post(f"{API}/timetable/slots", json={"subject_id": subj["id"], "weekday": 0, "start_time": "11:00", "end_time": "10:00"}).status_code == 422

    # most recent past Monday, 10:05 IST == 04:35 UTC -> matched to the slot automatically
    from datetime import datetime, timedelta, timezone

    day = datetime.now(timezone.utc).date() - timedelta(days=7)
    day -= timedelta(days=day.weekday())  # Monday, at least a week ago
    started = f"{day.isoformat()}T04:35:00Z"
    set_providers(asr=FakeASR([LECTURE_1, LECTURE_2]))
    s = user.post(f"{API}/sessions", json={"started_at": started}).json()
    assert s["subject_id"] == subj["id"]
    upload_chunks(client, user.h, s["id"])
    user.post(f"{API}/sessions/{s['id']}/finish")
    assert wait_for_status(user, s["id"])["status"] == "ready"

    brief = user.get(f"{API}/brief", params={"subject_id": subj["id"]}).json()
    assert brief["subject"]["name"] == "Data Structures"
    assert brief["must_revise"] and brief["based_on"] == [s["id"]]
    nxt = user.get(f"{API}/brief/next").json()
    assert nxt["subject"]["id"] == subj["id"]
    assert user.get(f"{API}/timetable/next").json()["subject"]["name"] == "Data Structures"

    # brief is cached until a new class is recorded
    again = user.get(f"{API}/brief", params={"subject_id": subj["id"]}).json()
    assert again["headline"] == brief["headline"]


def test_import_ics(client, user):
    ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
        "BEGIN:VEVENT\r\nSUMMARY:Operating Systems\r\nDTSTART;TZID=Asia/Kolkata:20261222T093000\r\n"
        "DTEND;TZID=Asia/Kolkata:20261222T103000\r\nLOCATION:Lab 2\r\nEND:VEVENT\r\n"
        "BEGIN:VEVENT\r\nSUMMARY:DBMS\r\nDTSTART:20261223T050000Z\r\nDTEND:20261223T060000Z\r\nEND:VEVENT\r\n"
        "BEGIN:VEVENT\r\nSUMMARY:Holiday\r\nDTSTART;VALUE=DATE:20261225\r\nDTEND;VALUE=DATE:20261226\r\nEND:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    r = user.post(f"{API}/timetable/import-ics", content=ics, headers={**user.h, "content-type": "text/calendar"})
    assert r.status_code == 200 and r.json()["slots_created"] == 2  # all-day event ignored
    tt = user.get(f"{API}/timetable").json()
    by = {t["subject"]["name"]: t for t in tt}
    assert by["Operating Systems"]["weekday"] == 1 and by["Operating Systems"]["start_time"] == "09:30"
    assert by["Operating Systems"]["room"] == "Lab 2"
    assert by["DBMS"]["weekday"] == 2 and by["DBMS"]["start_time"] == "10:30"  # 05:00Z -> 10:30 IST
    # importing again does not duplicate
    assert user.post(f"{API}/timetable/import-ics", content=ics, headers=user.h).json()["slots_created"] == 0


def test_import_timetable_image(client, user):
    r = user.post(f"{API}/timetable/import-image", files={"file": ("tt.jpg", b"\xff\xd8\xff\xe0" + b"\0" * 32, "image/jpeg")})
    assert r.status_code == 200 and r.json()["proposed"] and r.json()["committed"] is False
    assert user.get(f"{API}/timetable").json() == []
    r = user.post(f"{API}/timetable/import-image", params={"commit": True}, files={"file": ("tt.jpg", b"\xff\xd8\xff\xe0", "image/jpeg")})
    assert r.json()["slots_created"] == 1


def test_digest(client, user):
    done = run_lecture(client, user)
    d = user.get(f"{API}/digest").json()
    assert done["id"] in d["session_ids"]
    assert any("2026-12-22" in x or "assignment" in x.lower() for x in d["due_soon"]) or d["learned_today"]
    assert user.get(f"{API}/digest", params={"date": "2020-01-01"}).json()["session_ids"] == []  # nothing was recorded that day


def test_search_and_ask(client, user):
    done = run_lecture(client, user)
    hits = user.get(f"{API}/search", params={"q": "inorder traversal"}).json()["results"]
    assert hits and hits[0]["session_id"] == done["id"] and "inorder" in hits[0]["snippet"].lower()
    ans = user.post(f"{API}/ask", json={"question": "What is inorder traversal?"}).json()
    assert ans["sources"] == [done["id"]]
    none = user.post(f"{API}/ask", json={"question": "Explain quantum chromodynamics"}).json()
    assert none["sources"] == [] and "could not find" in none["answer"].lower()


# ---------------------------------------------------------------- tasks & calendar
def test_tasks_crud_and_calendar_feed(client, user):
    subj = user.post(f"{API}/subjects", json={"name": "Maths", "teacher": "Dr. R"}).json()
    user.post(f"{API}/timetable/slots", json={"subject_id": subj["id"], "weekday": 2, "start_time": "14:00", "end_time": "15:00", "room": "A1"})
    t = user.post(f"{API}/tasks", json={"title": "Submit lab record", "due_at": "2026-12-30T10:00:00Z", "kind": "homework"}).json()
    done_t = user.post(f"{API}/tasks", json={"title": "Old thing", "due_at": "2026-12-30T10:00:00Z"}).json()
    assert user.patch(f"{API}/tasks/{done_t['id']}", json={"done": True}).json()["done_at"]
    undated = user.post(f"{API}/tasks", json={"title": "Someday"}).json()
    order = [x["title"] for x in user.get(f"{API}/tasks", params={"done": False}).json()]
    assert order == ["Submit lab record", "Someday"]  # dated first, undated last

    info = user.get(f"{API}/calendar/info").json()
    path = info["feed_url"].split("testserver", 1)[1]
    feed = client.get(path)
    assert feed.status_code == 200 and feed.headers["content-type"].startswith("text/calendar")
    body = feed.text
    assert "BEGIN:VCALENDAR" in body and "RRULE:FREQ=WEEKLY" in body
    assert "SUMMARY:Maths" in body and "Revise Maths" in body
    assert "Due: Submit lab record" in body and "Old thing" not in body and "Someday" not in body
    assert "DTSTART:20261230T100000Z" in body
    assert all(len(line.encode()) <= 75 for line in body.split("\r\n"))
    # rotating the token kills the old URL
    user.post(f"{API}/calendar/rotate-token")
    assert client.get(path).status_code == 404
    assert client.get(f"{API}/calendar/feed/guess.ics").status_code == 404
    assert user.delete(f"{API}/tasks/{undated['id']}").status_code == 204


# ---------------------------------------------------------------- privacy
def test_export_and_account_deletion(client, make_user):
    u = make_user(keep_audio=True)
    run_lecture(client, u)
    export = u.get(f"{API}/me/export")
    assert export.status_code == 200
    data = export.json()
    assert data["user"]["email"] and data["sessions"][0]["note"]["transcript"]
    r = client.request("DELETE", f"{API}/me", json={"password": "wrong-password"}, headers=u.h)
    assert r.status_code == 403
    r = client.request("DELETE", f"{API}/me", json={"password": "correct-horse-battery"}, headers=u.h)
    assert r.status_code == 204
    assert u.get(f"{API}/me").status_code == 401
    left = [f for _, _, fs in os.walk(os.path.join(get_settings().data_dir, "files", "u", u.id)) for f in fs]
    assert left == []


def test_health_and_docs(client):
    assert client.get("/health").json()["status"] == "ok"
    paths = client.get("/openapi.json").json()["paths"]
    for p in ("/api/v1/sessions/{session_id}/chunks", "/api/v1/brief", "/api/v1/calendar/feed/{token}.ics"):
        assert p in paths


def test_llm_json_repair():
    """A real provider may wrap JSON in fences or return junk once; the client must recover."""
    from app.providers.llm_models import NotesOut

    replies = ["Sure! here you go", '```json\n{"title": "T", "summary": "S", "key_points": "just one"}\n```']

    class Dodgy:
        name, model = "dodgy", "dodgy"

        def complete(self, system, user, images=None, max_tokens=0):
            return replies.pop(0)

    out = LLMClient(Dodgy()).run("notes", {"transcript": "x"}, NotesOut)
    assert out.title == "T" and out.key_points == ["just one"]


def test_silence_does_not_become_invented_notes(client, user):
    """Whisper returns '!' or 'Thank you.' for silence: the session must fail clearly, not get a made-up summary."""
    for junk in ("!", "Thank you.", " . . . "):
        set_providers(asr=FakeASR([junk]))
        s = user.post(f"{API}/sessions", json={}).json()
        upload_chunks(client, user.h, s["id"], n=1)
        user.post(f"{API}/sessions/{s['id']}/finish")
        done = wait_for_status(user, s["id"])
        assert done["status"] == "failed" and "No speech detected" in done["error"]
        assert done["note"] is None
