"""The student's own study schedule: time shared out by how each subject is going, placed around the class timetable."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from tests.test_api import API

IST = ZoneInfo("Asia/Kolkata")


def _subjects(user, confidences):
    out = {}
    for name, conf in confidences.items():
        out[name] = user.post(f"{API}/subjects", json={"name": name, "confidence": conf}).json()["id"]
    return out


def _hours(user):
    return {n["name"]: n["suggested_hours_per_week"] for n in user.get(f"{API}/study-plan/needs").json()}


def _count(blocks, subj_id):
    return sum(1 for b in blocks if b["subject_id"] == subj_id)


def test_weaker_subjects_get_more_time_and_it_updates_when_progress_changes(client, user):
    ids = _subjects(user, {"Maths": 5, "Physics": 5, "Chemistry": 1, "Biology": 2})
    user.put(f"{API}/study-plan/settings", json={"weekly_hours": 10})
    h = _hours(user)
    assert h["Chemistry"] > h["Biology"] > h["Maths"] and h["Physics"] == h["Maths"]
    assert abs(sum(h.values()) - 10) <= 0.5  # the budget is shared out, not exceeded

    plan = user.post(f"{API}/study-plan/generate", json={"days": 7}).json()
    blocks = plan["blocks"]
    assert plan["created"] == len(blocks) > 0
    assert _count(blocks, ids["Chemistry"]) > _count(blocks, ids["Maths"])
    assert any("confidence 1/5" in r for n in plan["needs"] if n["name"] == "Chemistry" for r in n["reasons"])

    # the student gets on top of Chemistry and Maths slips: the plan follows
    user.patch(f"{API}/subjects/{ids['Chemistry']}", json={"confidence": 5})
    user.patch(f"{API}/subjects/{ids['Maths']}", json={"confidence": 1})
    again = user.post(f"{API}/study-plan/generate", json={"days": 7}).json()["blocks"]
    assert _count(again, ids["Maths"]) > _count(again, ids["Chemistry"])
    # regenerating replaces, it does not pile up
    assert len(user.get(f"{API}/study-plan", params={"to": (datetime.now(IST).date() + timedelta(days=8)).isoformat()}).json()) == len(again)


def test_blocks_avoid_classes_stay_in_windows_and_never_overlap(client, user):
    ids = _subjects(user, {"A": 1, "B": 3})
    today = datetime.now(IST).date()
    # a class on every weekday 18:00-19:30 sits inside the default 18:00-21:00 window
    for wd in range(7):
        assert user.post(f"{API}/timetable/slots", json={"subject_id": ids["A"], "weekday": wd, "start_time": "18:00", "end_time": "19:30"}).status_code == 201
    user.put(f"{API}/study-plan/settings", json={"weekly_hours": 20})
    blocks = user.post(f"{API}/study-plan/generate", json={"days": 7}).json()["blocks"]
    assert blocks
    spans = []
    for b in blocks:
        s = datetime.fromisoformat(b["start_at"].replace("Z", "+00:00")).astimezone(IST)
        e = datetime.fromisoformat(b["end_at"].replace("Z", "+00:00")).astimezone(IST)
        assert s.hour * 60 + s.minute >= 19 * 60 + 30 and e.hour * 60 + e.minute <= 21 * 60  # only the free part of the evening
        spans.append((s, e))
    spans.sort()
    assert all(spans[i][1] <= spans[i + 1][0] for i in range(len(spans) - 1))
    assert max(sum(1 for s, _ in spans if s.date() == d) for d in {s.date() for s, _ in spans}) <= 4  # 2 subjects x 2 per day


def test_manual_moved_and_done_blocks_survive_replanning(client, user):
    ids = _subjects(user, {"A": 1, "B": 1})
    first = user.post(f"{API}/study-plan/generate", json={"days": 3}).json()["blocks"]
    assert len(first) >= 3
    keep_done, keep_moved, drop = first[0], first[1], first[2]
    assert user.patch(f"{API}/study-plan/blocks/{keep_done['id']}", json={"status": "done"}).status_code == 200
    moved = user.patch(f"{API}/study-plan/blocks/{keep_moved['id']}", json={"note": "lab revision"}).json()
    assert moved["note"] == "lab revision"
    new_start = datetime.fromisoformat(keep_moved["start_at"].replace("Z", "+00:00")) + timedelta(hours=1)
    moved = user.patch(f"{API}/study-plan/blocks/{keep_moved['id']}", json={"start_at": new_start.isoformat(), "end_at": (new_start + timedelta(minutes=30)).isoformat()}).json()
    assert moved["source"] == "manual"
    own = user.post(f"{API}/study-plan/blocks", json={"subject_id": ids["A"], "start_at": (datetime.now(timezone.utc) + timedelta(days=1, hours=2)).isoformat(),
                                                      "end_at": (datetime.now(timezone.utc) + timedelta(days=1, hours=3)).isoformat()})
    assert own.status_code == 201

    user.post(f"{API}/study-plan/generate", json={"days": 3})
    ids_now = {b["id"]: b for b in user.get(f"{API}/study-plan", params={"to": (datetime.now(IST).date() + timedelta(days=4)).isoformat()}).json()}
    assert keep_done["id"] in ids_now and ids_now[keep_done["id"]]["status"] == "done"
    assert keep_moved["id"] in ids_now and own.json()["id"] in ids_now
    assert drop["id"] not in ids_now  # a block the planner made and nobody touched is replaced


def test_exam_date_raises_priority_and_can_be_cleared(client, user):
    ids = _subjects(user, {"X": 3, "Y": 3})
    base = _hours(user)
    assert base["X"] == base["Y"]
    exam = (datetime.now(IST).date() + timedelta(days=5)).isoformat()
    assert user.patch(f"{API}/subjects/{ids['X']}", json={"exam_date": exam}).json()["exam_date"] == exam
    soon = _hours(user)
    assert soon["X"] > soon["Y"]
    need = next(n for n in user.get(f"{API}/study-plan/needs").json() if n["name"] == "X")
    assert need["days_to_exam"] == 5 and any("Exam in 5" in r for r in need["reasons"])
    assert user.patch(f"{API}/subjects/{ids['X']}", json={"exam_date": None}).json()["exam_date"] is None
    assert _hours(user)["X"] == _hours(user)["Y"]


def test_mock_test_mistakes_and_forgotten_cards_count_as_signals(client, user):
    ids = _subjects(user, {"Strong": 3, "Struggling": 3})
    for i in range(4):  # cards the student keeps forgetting
        c = user.post(f"{API}/cards", json={"front": f"q{i}", "back": "a", "subject_id": ids["Struggling"]}).json()
        user.post(f"{API}/cards/{c['id']}/review", json={"rating": "again"})
    for i in range(4):  # and cards they know
        c = user.post(f"{API}/cards", json={"front": f"s{i}", "back": "a", "subject_id": ids["Strong"]}).json()
        user.post(f"{API}/cards/{c['id']}/review", json={"rating": "easy"})
    needs = {n["name"]: n for n in user.get(f"{API}/study-plan/needs").json()}
    assert needs["Struggling"]["signals"]["cards"] > needs["Strong"]["signals"]["cards"]
    assert needs["Struggling"]["suggested_hours_per_week"] > needs["Strong"]["suggested_hours_per_week"]


def test_settings_validation_and_custom_windows(client, user):
    ids = _subjects(user, {"A": 3})
    bad = user.put(f"{API}/study-plan/settings", json={"windows": [{"weekday": 0, "start": "20:00", "end": "19:00"}]})
    assert bad.status_code == 422
    ok = user.put(f"{API}/study-plan/settings", json={"windows": [{"weekday": d, "start": "06:00", "end": "07:30"} for d in range(7)]})
    assert ok.status_code == 200 and ok.json()["custom_windows"]
    blocks = user.post(f"{API}/study-plan/generate", json={"days": 7}).json()["blocks"]
    assert blocks and all(datetime.fromisoformat(b["start_at"].replace("Z", "+00:00")).astimezone(IST).hour in (6, 7) for b in blocks)
    reset = user.put(f"{API}/study-plan/settings", json={"windows": []}).json()
    assert not reset["custom_windows"] and reset["windows"][0]["start"] == "18:00"


def test_study_blocks_reach_the_calendar_feed_and_are_private(client, user, make_user):
    ids = _subjects(user, {"Physics": 1})
    user.post(f"{API}/study-plan/generate", json={"days": 3})
    feed = user.get(f"{API}/calendar/info").json()["feed_url"].split("testserver", 1)[1]
    ics = client.get(feed).text
    assert "SUMMARY:Study: Physics" in ics

    blk = user.get(f"{API}/study-plan").json()[0]
    other = make_user()
    assert other.patch(f"{API}/study-plan/blocks/{blk['id']}", json={"status": "done"}).status_code == 404
    assert other.delete(f"{API}/study-plan/blocks/{blk['id']}").status_code == 404
    assert other.get(f"{API}/study-plan").json() == []
    assert user.delete(f"{API}/study-plan/blocks/{blk['id']}").status_code == 204
    export = user.get(f"{API}/me/export").json()
    assert "study_plan" in export and export["study_plan"]["subject_settings"][0]["confidence"] == 1


def test_no_subjects_means_an_empty_plan(client, user):
    r = user.post(f"{API}/study-plan/generate").json()
    assert r == {"created": 0, "needs": [], "blocks": []}


def test_edit_one_class_in_place(client, user, make_user):
    a = user.post(f"{API}/subjects", json={"name": "Maths"}).json()["id"]
    b = user.post(f"{API}/subjects", json={"name": "Physics"}).json()["id"]
    slot = user.post(f"{API}/timetable/slots", json={"subject_id": a, "weekday": 1, "start_time": "10:00", "end_time": "11:00", "room": "B1"}).json()

    r = user.patch(f"{API}/timetable/slots/{slot['id']}", json={"room": "C7"})
    assert r.status_code == 200 and r.json()["room"] == "C7" and r.json()["start_time"] == "10:00"  # only the room changed
    r = user.patch(f"{API}/timetable/slots/{slot['id']}", json={"start_time": "11:30", "end_time": "12:30", "weekday": 3})
    assert (r.json()["weekday"], r.json()["start_time"], r.json()["end_time"]) == (3, "11:30", "12:30")
    assert user.patch(f"{API}/timetable/slots/{slot['id']}", json={"subject_id": b}).json()["subject"]["name"] == "Physics"
    assert len(user.get(f"{API}/timetable").json()) == 1  # edited, not duplicated

    # a half-changed time that would end before it starts is refused, and nothing is saved
    assert user.patch(f"{API}/timetable/slots/{slot['id']}", json={"end_time": "09:00"}).status_code == 422
    assert user.get(f"{API}/timetable").json()[0]["end_time"] == "12:30"
    assert user.patch(f"{API}/timetable/slots/{slot['id']}", json={"subject_id": "nope"}).status_code == 404

    other = make_user()
    assert other.patch(f"{API}/timetable/slots/{slot['id']}", json={"room": "hack"}).status_code == 404
    other_subj = other.post(f"{API}/subjects", json={"name": "X"}).json()["id"]
    assert user.patch(f"{API}/timetable/slots/{slot['id']}", json={"subject_id": other_subj}).status_code == 404  # not someone else's subject


def test_cards_filter_by_topic(client, user):
    for i, topic in enumerate(["Heaps", "Heaps", "Trees"]):
        user.post(f"{API}/cards", json={"front": f"q{i}", "back": "a", "topic": topic})
    heaps = user.get(f"{API}/cards", params={"topic": "heaps"}).json()  # case-insensitive
    assert len(heaps) == 2 and all(c["topic"] == "Heaps" for c in heaps)
    assert len(user.get(f"{API}/cards", params={"topic": "Trees", "due": True}).json()) == 1
    assert user.get(f"{API}/cards", params={"topic": "Nothing"}).json() == []
    assert len(user.get(f"{API}/cards").json()) == 3
