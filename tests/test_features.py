"""Tests for: dual mics, button marks, concept blocks, flashcards + spaced repetition, mock-test review, peer sharing,
revision guide, insights, device hello/heartbeat, output language."""
import types

import pytest

from app.pipeline.cards import schedule
from app.pipeline.process import build_timeline, marks_with_context
from app.providers import set_providers
from app.providers.base import Transcript
from app.providers.mock import MockLLM
from tests.conftest import PCM, FakeASR, upload_chunks, wait_for_status
from tests.test_api import API, LECTURE_1, LECTURE_2, run_lecture

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


class RoleASR:
    """Teacher mic gets the lecture; the whisper mic (asked via the hint) gets the student's murmur."""

    name = "role"

    def __init__(self, teacher, student):
        self.teacher, self.student = teacher, student

    def transcribe(self, audio, filename, mime, language=None, hint=None):
        text = self.student if hint and "whisper" in hint else self.teacher
        return Transcript(text=text, language="en", duration_s=30.0)


class SpyLLM:
    name, model = "spy", "spy"

    def __init__(self):
        self.inner, self.payloads = MockLLM(), {}

    def run_task(self, task, payload):
        self.payloads[task] = payload
        return self.inner.run_task(task, payload)


def post_chunk(client, headers, sid, seq, track="teacher", data=PCM):
    return client.post(
        f"{API}/sessions/{sid}/chunks",
        params={"seq": seq, "fmt": "pcm16", "track": track},
        content=data,
        headers={**headers, "content-type": "application/octet-stream"},
    )


# ---------------------------------------------------------------- dual mics + button marks
def test_dual_track_and_marks(client, user):
    set_providers(asr=RoleASR(LECTURE_1 + " " + LECTURE_2, "Why is the root visited second? WHISPERSECRET"))
    dev = user.post(f"{API}/devices", json={}).json()
    dh = {"Authorization": f"Bearer {dev['token']}"}
    s = client.post(f"{API}/sessions", json={"source": "pendant"}, headers=dh).json()
    sid = s["id"]

    assert post_chunk(client, dh, sid, 0, "teacher").status_code == 201
    assert post_chunk(client, dh, sid, 0, "student").status_code == 201  # same seq, other track: fine
    dup = post_chunk(client, dh, sid, 0, "student")
    assert dup.status_code == 200 and dup.json()["status"] == "duplicate" and dup.json()["track"] == "student"
    assert post_chunk(client, dh, sid, 1, "robot").status_code == 422

    # the pendant's button, via the device token
    imp = client.post(f"{API}/sessions/{sid}/marks", json={"offset_s": 5, "kind": "important"}, headers=dh)
    assert imp.status_code == 201
    again = client.post(f"{API}/sessions/{sid}/marks", json={"offset_s": 5.4, "kind": "important"}, headers=dh)
    assert again.json()["id"] == imp.json()["id"]  # retry-safe
    assert client.post(f"{API}/sessions/{sid}/marks", json={"offset_s": 12, "kind": "doubt"}, headers=dh).status_code == 201
    assert client.post(f"{API}/sessions/{sid}/marks", json={"offset_s": -1}, headers=dh).status_code == 422

    # expected_chunks counts the teacher track only
    assert client.post(f"{API}/sessions/{sid}/finish", json={"expected_chunks": 1}, headers=dh).status_code == 200
    done = wait_for_status(user, sid)
    assert done["status"] == "ready" and len(done["marks"]) == 2
    assert client.post(f"{API}/sessions/{sid}/marks", json={"offset_s": 20}, headers=dh).status_code == 409

    note = user.get(f"{API}/sessions/{sid}/note").json()
    assert note["student_voice"].startswith("Why is the root")
    assert "WHISPERSECRET" not in note["transcript"]  # whispers never leak into the lecture transcript
    assert note["marked_moments"] and note["marked_moments"][0]["at_s"] == 5.0
    assert "binary trees" in note["marked_moments"][0]["what_was_said"]
    sources = {d["source"] for d in note["doubts"]}
    assert sources == {"mark", "whisper"} and all(d["covered"] is False for d in note["doubts"])


def test_mark_context_looks_back_before_the_press():
    chunk = types.SimpleNamespace(
        track="teacher", seq=0, duration_s=60.0, text="x",
        segments=[{"start": 0, "end": 10, "text": "old stuff"}, {"start": 40, "end": 55, "text": "the key formula"}],
    )
    s = types.SimpleNamespace(chunks=[chunk], marks=[types.SimpleNamespace(offset_s=58.0, kind="important", label="")])
    ctx = marks_with_context(s, build_timeline(s))[0]["context"]
    assert "the key formula" in ctx and "old stuff" not in ctx
    # no overlap at all: falls back to the closest segment instead of an empty context
    s.marks = [types.SimpleNamespace(offset_s=300.0, kind="doubt", label="")]
    assert marks_with_context(s, build_timeline(s))[0]["context"] == "the key formula"


# ---------------------------------------------------------------- concept blocks, textbook, self-study
def test_concept_blocks_pair_audio_with_textbook_photo(client, user):
    set_providers(asr=FakeASR([LECTURE_1]))
    s = user.post(f"{API}/sessions", json={}).json()
    upload_chunks(client, user.h, s["id"], n=1)
    r = client.post(f"{API}/sessions/{s['id']}/snapshots", params={"kind": "textbook"}, content=JPEG, headers=user.h)
    assert r.status_code == 201 and r.json()["kind"] == "textbook"
    snap_id = r.json()["id"]
    user.post(f"{API}/sessions/{s['id']}/finish")
    done = wait_for_status(user, s["id"])
    note = done["note"]
    assert note["board_text"].startswith("[Textbook page 1]")
    block = note["concept_blocks"][0]
    assert "audio" in block["sources"] and "textbook" in block["sources"]
    assert block["snapshot_ids"] == [snap_id]  # the block points at the actual photo
    assert user.get(f"{API}/sessions/{s['id']}").json()["snapshots"][0]["kind"] == "textbook"  # the hint wins


def test_self_study_from_textbook_pages_only(client, user):
    s = user.post(f"{API}/sessions", json={"source": "self_study", "title": "Chapter 4"}).json()
    for i in range(2):
        client.post(f"{API}/sessions/{s['id']}/snapshots", params={"kind": "textbook"}, content=JPEG + bytes([i]), headers=user.h)
    user.post(f"{API}/sessions/{s['id']}/finish")
    done = wait_for_status(user, s["id"])
    assert done["status"] == "ready" and done["title"] == "Chapter 4"
    assert len(done["note"]["concept_blocks"]) >= 1
    # it feeds the digest and the Q&A like any lecture
    assert s["id"] in user.get(f"{API}/digest").json()["session_ids"]


# ---------------------------------------------------------------- flashcards + spaced repetition
def test_cards_generated_skip_flagged_and_schedule(client, user):
    done = run_lecture(client, user)
    cards = user.get(f"{API}/sessions/{done['id']}/cards").json()
    assert 3 <= len(cards) <= 12
    assert all("FLAGME" not in c["front"] + c["back"] for c in cards)  # the error check flagged it: no card built on it
    assert all(c["source"] == "lecture" and c["reps"] == 0 for c in cards)

    assert user.get(f"{API}/cards/stats").json()["due_now"] == len(cards)
    c = cards[0]
    r = user.post(f"{API}/cards/{c['id']}/review", json={"rating": "good"}).json()
    assert r["next_interval_days"] == 1.0 and r["card"]["reps"] == 1
    assert user.post(f"{API}/cards/{c['id']}/review", json={"rating": "good"}).json()["next_interval_days"] == 3.0
    lapsed = user.post(f"{API}/cards/{c['id']}/review", json={"rating": "again"}).json()
    assert lapsed["card"]["lapses"] == 1 and lapsed["card"]["reps"] == 0 and lapsed["card"]["ease"] < 2.5
    assert user.post(f"{API}/cards/{c['id']}/review", json={"rating": "wow"}).status_code == 422

    due_ids = {x["id"] for x in user.get(f"{API}/cards", params={"due": True}).json()}
    assert c["id"] not in due_ids  # a forgotten card comes back in 10 minutes, not instantly
    assert all(x["id"] in due_ids for x in cards[1:])  # untouched cards are still due
    # manual card, edit, delete
    mine = user.post(f"{API}/cards", json={"front": "Q?", "back": "A"}).json()
    assert mine["source"] == "manual"
    assert user.patch(f"{API}/cards/{mine['id']}", json={"back": "B"}).json()["back"] == "B"
    assert user.delete(f"{API}/cards/{mine['id']}").status_code == 204


def test_cards_are_private(client, make_user):
    a, b = make_user(), make_user()
    done = run_lecture(client, a)
    card = a.get(f"{API}/sessions/{done['id']}/cards").json()[0]
    assert b.post(f"{API}/cards/{card['id']}/review", json={"rating": "easy"}).status_code == 404
    assert b.delete(f"{API}/cards/{card['id']}").status_code == 404
    assert b.get(f"{API}/sessions/{done['id']}/cards").status_code == 404
    assert b.get(f"{API}/cards").json() == []


def test_reprocess_keeps_reviewed_cards_without_duplicates(client, user):
    done = run_lecture(client, user)
    before = user.get(f"{API}/sessions/{done['id']}/cards").json()
    reviewed = before[0]
    user.post(f"{API}/cards/{reviewed['id']}/review", json={"rating": "good"})
    user.post(f"{API}/sessions/{done['id']}/reprocess")
    wait_for_status(user, done["id"])
    after = user.get(f"{API}/sessions/{done['id']}/cards").json()
    fronts = [c["front"].lower() for c in after]
    assert len(fronts) == len(set(fronts))  # no duplicates
    assert reviewed["id"] in {c["id"] for c in after}  # the card the student already studied survived


def test_srs_intervals_grow():
    card = types.SimpleNamespace(ease=2.5, interval_days=0.0, reps=0, lapses=0, due_at=None, last_reviewed_at=None)
    seen = [schedule(card, "good") for _ in range(4)]
    assert seen[:2] == [1.0, 3.0] and seen[2] == 7.5 and seen[3] > seen[2]
    easy = types.SimpleNamespace(ease=2.5, interval_days=10.0, reps=5, lapses=0, due_at=None, last_reviewed_at=None)
    schedule(easy, "easy")
    assert easy.interval_days == 32.5 and easy.ease == 2.65
    hard = types.SimpleNamespace(ease=2.5, interval_days=10.0, reps=5, lapses=0, due_at=None, last_reviewed_at=None)
    schedule(hard, "hard")
    assert hard.interval_days == 12.0 and hard.ease == 2.35


# ---------------------------------------------------------------- mock-test error fixes
def test_test_review_photos_and_text(client, user):
    subj = user.post(f"{API}/subjects", json={"name": "Maths"}).json()
    r = user.post(f"{API}/test-reviews", data={"subject_id": subj["id"], "answer_key": "1:A 2:C"},
                  files=[("files", ("p1.jpg", JPEG, "image/jpeg")), ("files", ("p2.jpg", JPEG + b"1", "image/jpeg"))])
    assert r.status_code == 202, r.text
    review = user.get(f"{API}/test-reviews/{r.json()['id']}").json()
    assert review["status"] == "ready"
    items = review["result"]["items"]
    assert [i["correct"] for i in items] == [True, False] and items[1]["error_type"] == "careless"
    assert review["title"] == "Maths test (1/2)"

    mistakes = user.get(f"{API}/cards", params={"source": "mock_test"}).json()
    assert len(mistakes) == 1 and "Fix:" in mistakes[0]["back"] and mistakes[0]["topic"] == "Mock Topic"

    weak = user.get(f"{API}/insights").json()["weak_topics"]
    assert weak and weak[0] == {"topic": "Mock Topic", "mistakes": 1}

    # text only works too; bad input is refused
    assert user.post(f"{API}/test-reviews", data={"typed_text": "Q1 ... my answer ..."}).status_code == 202
    assert user.post(f"{API}/test-reviews").status_code == 400
    pdf = user.post(f"{API}/test-reviews", files=[("files", ("t.pdf", b"%PDF-1.4 ...", "application/pdf"))])
    assert pdf.status_code == 415 and "photos" in pdf.json()["detail"]
    nine = [("files", (f"{i}.jpg", JPEG + bytes([i]), "image/jpeg")) for i in range(9)]
    assert user.post(f"{API}/test-reviews", files=nine).status_code == 413

    # delete removes the review and its cards
    assert user.delete(f"{API}/test-reviews/{review['id']}").status_code == 204
    left = user.get(f"{API}/cards", params={"source": "mock_test"}).json()
    assert len(left) == 1  # only the card from the OTHER (text) review remains
    assert user.get(f"{API}/test-reviews/{review['id']}").status_code == 404


def test_test_review_is_private_and_ai_solved_is_labelled(client, make_user):
    a, b = make_user(), make_user()
    r = a.post(f"{API}/test-reviews", data={"typed_text": "Q: 2+2? A: 5"}).json()
    assert b.get(f"{API}/test-reviews/{r['id']}").status_code == 404
    assert b.delete(f"{API}/test-reviews/{r['id']}").status_code == 404
    assert b.get(f"{API}/test-reviews").json() == []

    class AISolved(MockLLM):
        def _testreview(self, p):
            out = super()._testreview(p)
            out["items"][1]["answer_source"] = "ai_solved"
            return out

    set_providers(llm=AISolved())
    r2 = a.post(f"{API}/test-reviews", data={"typed_text": "Q: ..."}).json()
    card = [c for c in a.get(f"{API}/cards", params={"source": "mock_test"}).json()][-1]
    assert r2["id"] and "verify" in card["back"].lower()  # an AI-solved answer is never presented as certain


# ---------------------------------------------------------------- peer notes
def test_peer_share_link_is_safe(client, user, make_user):
    set_providers(asr=RoleASR("<script>alert(1)</script> Binary trees are explained here today in class.", "WHISPERSECRET question"))
    s = user.post(f"{API}/sessions", json={}).json()
    post_chunk(client, user.h, s["id"], 0, "teacher")
    post_chunk(client, user.h, s["id"], 0, "student")
    snap = client.post(f"{API}/sessions/{s['id']}/snapshots", content=JPEG, headers=user.h).json()
    assert user.post(f"{API}/sessions/{s['id']}/share").status_code == 409  # not ready yet
    user.post(f"{API}/sessions/{s['id']}/finish")
    wait_for_status(user, s["id"])

    link = user.post(f"{API}/sessions/{s['id']}/share").json()
    path_json, path_view = (link[k].split("testserver", 1)[1] for k in ("json_url", "view_url"))
    pub = client.get(path_json)  # no Authorization header: a classmate with no account
    assert pub.status_code == 200
    data = pub.json()
    assert data["summary"] and data["key_points"] and data["shared_by"] == "a KognitPod student"
    blob = pub.text
    for secret in ("WHISPERSECRET", "transcript", "doubts", "flags", "marked_moments", user.id):
        assert secret not in blob, secret

    page = client.get(path_view)
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert "<script>alert" not in page.text and "&lt;script&gt;" in page.text  # escaped, not executed
    assert "default-src 'none'" in page.headers["content-security-policy"]

    # photos are private unless the owner opts in
    assert client.get(path_json + f"/images/{snap['id']}").status_code == 404
    link2 = user.post(f"{API}/sessions/{s['id']}/share", json={"include_images": True}).json()
    assert link2["token"] == link["token"]  # same link, now with photos
    img = client.get(path_json + f"/images/{snap['id']}")
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"

    # someone else cannot create or revoke a share, and revoking kills the link
    other = make_user()
    assert other.post(f"{API}/sessions/{s['id']}/share").status_code == 404
    assert other.delete(f"{API}/sessions/{s['id']}/share").status_code == 404
    assert user.delete(f"{API}/sessions/{s['id']}/share").status_code == 204
    assert client.get(path_json).status_code == 404 and client.get(path_view).status_code == 404
    assert client.get(f"{API}/shared/not-a-token").status_code == 404


# ---------------------------------------------------------------- guide + insights
def test_revision_guide_and_insights(client, user):
    subj = user.post(f"{API}/subjects", json={"name": "Data Structures"}).json()
    set_providers(asr=RoleASR(LECTURE_1 + " " + LECTURE_2, "Why is the root visited second?"))
    s = user.post(f"{API}/sessions", json={"subject_id": subj["id"]}).json()
    post_chunk(client, user.h, s["id"], 0, "teacher")
    post_chunk(client, user.h, s["id"], 0, "student")
    user.post(f"{API}/sessions/{s['id']}/finish")
    wait_for_status(user, s["id"])
    user.post(f"{API}/test-reviews", data={"typed_text": "Q: ...", "subject_id": subj["id"]})

    guide = user.get(f"{API}/subjects/{subj['id']}/guide").json()
    assert guide["based_on"] == 1 and guide["outline"] and guide["stressed"]
    assert guide["common_mistakes"] and "Mock Topic" in guide["common_mistakes"][0]  # from the mock test
    assert guide["open_doubts"] and "root" in guide["open_doubts"][0]
    assert user.get(f"{API}/subjects/{subj['id']}/guide").json()["title"] == guide["title"]  # cached
    empty = user.post(f"{API}/subjects", json={"name": "Empty"}).json()
    assert "No recorded classes" in user.get(f"{API}/subjects/{empty['id']}/guide").json()["title"]

    ins = user.get(f"{API}/insights").json()
    assert ins["week"]["classes_captured"] == 1 and ins["streak_days"] >= 1
    assert ins["cards"]["total"] >= 1 and ins["open_doubts"] and ins["weak_topics"][0]["topic"] == "Mock Topic"
    assert user.get(f"{API}/digest").json()["cards_due"] >= 1


# ---------------------------------------------------------------- device + language + privacy
def test_device_hello_and_heartbeat(client, user):
    dev = user.post(f"{API}/devices", json={"name": "P1"}).json()
    dh = {"Authorization": f"Bearer {dev['token']}"}
    hello = client.get(f"{API}/device/hello", headers=dh).json()
    assert hello["server_time"].endswith("Z") and hello["consent_recording"] is True
    assert hello["recommended"]["fmt"] == "ima_adpcm" and hello["recommended"]["tracks"] == ["teacher", "student"]
    assert client.post(f"{API}/device/heartbeat", json={"battery_pct": 12, "firmware": "0.3.1"}, headers=dh).json()["battery_pct"] == 12
    listed = user.get(f"{API}/devices").json()[0]
    assert listed["battery_pct"] == 12 and listed["firmware"] == "0.3.1" and listed["battery_reported_at"]
    assert client.post(f"{API}/device/heartbeat", json={"battery_pct": 101}, headers=dh).status_code == 422
    assert user.get(f"{API}/device/hello").status_code == 403  # a user token is not a pendant


def test_output_language_reaches_the_prompts(client, user):
    spy = SpyLLM()
    set_providers(llm=spy)
    assert user.patch(f"{API}/me", json={"output_language": "Tamil"}).json()["output_language"] == "Tamil"
    run_lecture(client, user)
    assert spy.payloads["notes"]["output_language"] == "Tamil"
    assert spy.payloads["cards"]["output_language"] == "Tamil"
    assert spy.payloads["notes"]["source"] == "phone"


def test_export_and_deletion_cover_new_data(client, make_user):
    import os

    from app.config import get_settings

    u = make_user(keep_audio=True)
    done = run_lecture(client, u)
    client.post(f"{API}/sessions/{done['id']}/marks", json={"offset_s": 1}, headers=u.h)  # 409: finished, ignored
    u.post(f"{API}/test-reviews", data={"typed_text": "Q"}, files=[("files", ("p.jpg", JPEG, "image/jpeg"))])
    u.post(f"{API}/sessions/{done['id']}/share")
    data = u.get(f"{API}/me/export").json()
    assert data["flashcards"] and data["test_reviews"] and data["sessions"][0]["shared"] is True
    assert "concept_blocks" in data["sessions"][0]["note"]
    r = client.request("DELETE", f"{API}/me", json={"password": "correct-horse-battery"}, headers=u.h)
    assert r.status_code == 204
    left = [f for _, _, fs in os.walk(os.path.join(get_settings().data_dir, "files", "u", u.id)) for f in fs]
    assert left == []  # lecture files, snapshots and test-sheet photos are all gone


def test_deleting_a_session_removes_its_lecture_cards_only(client, user):
    done = run_lecture(client, user)
    mine = user.post(f"{API}/cards", json={"front": "keep me", "back": "yes"}).json()
    assert user.get(f"{API}/cards/stats").json()["total"] > 1
    user.delete(f"{API}/sessions/{done['id']}")
    left = user.get(f"{API}/cards").json()
    assert [c["id"] for c in left] == [mine["id"]]


def test_language_switch_regenerates_brief_digest_and_ask(client, user):
    spy = SpyLLM()
    set_providers(llm=spy)
    subj = user.post(f"{API}/subjects", json={"name": "Data Structures"}).json()
    run_lecture(client, user, subject_id=subj["id"])

    user.patch(f"{API}/me", json={"output_language": "Tamil"})
    assert user.get(f"{API}/brief", params={"subject_id": subj["id"]}).status_code == 200
    assert spy.payloads["brief"]["output_language"] == "Tamil"
    assert user.get(f"{API}/digest").status_code == 200
    assert spy.payloads["digest"]["output_language"] == "Tamil"
    assert user.post(f"{API}/ask", json={"question": "binary trees"}).status_code == 200
    assert spy.payloads["ask"]["output_language"] == "Tamil"

    # switching back must not serve the cached Tamil brief/digest
    user.patch(f"{API}/me", json={"output_language": "English"})
    user.get(f"{API}/brief", params={"subject_id": subj["id"]})
    assert spy.payloads["brief"]["output_language"] == "English"
    user.get(f"{API}/digest")
    assert spy.payloads["digest"]["output_language"] == "English"


def test_rewrite_in_new_language_updates_note_and_share_page(client, user):
    user.patch(f"{API}/me", json={"output_language": "Tamil"})
    s = run_lecture(client, user)
    assert s["status"] == "ready"
    note = user.get(f"{API}/sessions/{s['id']}").json()["note"]
    assert note["language"] == "Tamil"

    link = user.post(f"{API}/sessions/{s['id']}/share").json()
    path_json, path_view = (link[k].split("testserver", 1)[1] for k in ("json_url", "view_url"))
    page = client.get(path_view).text
    assert "<html lang='ta'>" in page and "முக்கிய குறிப்புகள்" in page  # Tamil labels around the Tamil note
    assert client.get(path_json).json()["language"] == "Tamil"

    tasks_before = len(user.get(f"{API}/tasks").json())
    user.patch(f"{API}/me", json={"output_language": "English"})
    assert user.get(f"{API}/sessions/{s['id']}").json()["note"]["language"] == "Tamil"  # old notes are not touched silently
    assert user.post(f"{API}/sessions/{s['id']}/reprocess").status_code == 200  # the 'Rewrite in my language' button
    assert wait_for_status(user, s["id"])["status"] == "ready"
    assert user.get(f"{API}/sessions/{s['id']}").json()["note"]["language"] == "English"
    assert len(user.get(f"{API}/tasks").json()) == tasks_before  # no duplicate tasks

    # same link now serves the English version, with English labels
    page = client.get(path_view).text
    assert "<html lang='en'>" in page and "Key points" in page


def test_old_database_gets_the_new_column(tmp_path):
    import sqlalchemy as sa

    import app.db as dbm

    eng = sa.create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with eng.begin() as c:
        c.execute(sa.text("CREATE TABLE notes (id VARCHAR(32) PRIMARY KEY, session_id VARCHAR(32), user_id VARCHAR(32))"))
        c.execute(sa.text("INSERT INTO notes VALUES ('n1','s1','u1')"))
    old = dbm.engine
    dbm.engine = eng
    try:
        dbm._add_missing_columns()
    finally:
        dbm.engine = old
    with eng.begin() as c:
        cols = {r[1] for r in c.execute(sa.text("PRAGMA table_info(notes)"))}
        assert "language" in cols and "title" in cols
        assert c.execute(sa.text("SELECT language FROM notes")).scalar() == "English"


def test_db_storage_keeps_files_in_the_database(client, user, monkeypatch):
    """For hosts with no persistent disk (Render free tier): photos and in-flight audio live in the database."""
    import app.storage as storage_mod
    from app.db import SessionLocal
    from app.models import Blob

    monkeypatch.setattr(storage_mod, "_storage", storage_mod.DbStorage())
    st = storage_mod.get_storage()
    st.save("u/a/s/b/x.bin", b"123")
    st.save("u/a/s/b/x.bin", b"456")  # overwrite
    assert st.read("u/a/s/b/x.bin") == b"456"
    st.save("u/a/s/bb/y.bin", b"789")
    st.delete_tree("u/a/s/b")  # must not touch the sibling folder "bb"
    with pytest.raises(FileNotFoundError):
        st.read("u/a/s/b/x.bin")
    assert st.read("u/a/s/bb/y.bin") == b"789"
    st.delete("u/a/s/bb/y.bin")

    set_providers(asr=RoleASR(LECTURE_1, ""))
    s = user.post(f"{API}/sessions", json={}).json()
    post_chunk(client, user.h, s["id"], 0, "teacher")
    snap = client.post(f"{API}/sessions/{s['id']}/snapshots", content=JPEG, headers=user.h).json()
    with SessionLocal() as db:
        assert db.query(Blob).count() == 2  # one audio chunk + one photo, no files on disk
    user.post(f"{API}/sessions/{s['id']}/finish")
    assert wait_for_status(user, s["id"])["status"] == "ready"
    with SessionLocal() as db:
        assert db.query(Blob).count() == 1  # raw audio deleted after transcription, photo kept
    img = client.get(f"{API}/sessions/{s['id']}/snapshots/{snap['id']}/image", headers=user.h)
    assert img.status_code == 200 and img.content == JPEG
    assert user.delete(f"{API}/sessions/{s['id']}").status_code == 204
    with SessionLocal() as db:
        assert db.query(Blob).count() == 0
