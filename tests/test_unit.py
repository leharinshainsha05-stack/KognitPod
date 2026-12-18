import pytest

from app.ics import _fold, parse_ics
from app.pipeline.process import split_text
from app.providers.base import parse_json_loose
from app.security import hash_password, verify_password
from app.storage import LocalStorage
from app.timeutil import get_tz, parse_due


def test_split_text_respects_limit_and_loses_nothing():
    text = " ".join(f"Sentence number {i} is here." for i in range(200))
    parts = split_text(text, 300)
    assert all(len(p) <= 300 for p in parts) and len(parts) > 5
    assert " ".join(parts).split() == text.split()
    assert split_text("x" * 1000, 300) == ["x" * 300] * 3 + ["x" * 100]
    assert split_text("short.", 300) == ["short."]


def test_parse_json_loose():
    assert parse_json_loose('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_loose('Here: {"a": {"b": 2}} done') == {"a": {"b": 2}}
    with pytest.raises(ValueError):
        parse_json_loose("no json here")
    with pytest.raises(ValueError):
        parse_json_loose("[1, 2]")


def test_parse_due():
    tz = get_tz("Asia/Kolkata")
    assert parse_due("2026-12-22", tz).isoformat() == "2026-12-22T03:30:00"
    assert parse_due("2026-12-22T18:00", tz).isoformat() == "2026-12-22T12:30:00"
    assert parse_due("2026-12-22T18:00:00Z", tz).isoformat() == "2026-12-22T18:00:00"
    for junk in (None, "", "next friday", "null", "2026-13-45"):
        assert parse_due(junk, tz) is None


def test_password_hashing():
    h = hash_password("secret-pass")
    assert verify_password("secret-pass", h) and not verify_password("other", h)
    assert not verify_password("x", "garbage")


def test_storage_blocks_path_traversal(tmp_path):
    st = LocalStorage(str(tmp_path))
    st.save("a/b.bin", b"hi")
    assert st.read("a/b.bin") == b"hi"
    with pytest.raises(ValueError):
        st.save("../escape.bin", b"x")
    st.delete("../escape.bin")  # silently ignored, never touches outside
    st.delete_tree("a")
    assert not (tmp_path / "a").exists()


def test_ics_fold_unicode_safe():
    line = "SUMMARY:" + "नमस्ते " * 30
    folded = _fold(line)
    assert all(len(p.encode()) <= 75 for p in folded.split("\r\n"))
    assert folded.replace("\r\n ", "") == line


def test_parse_ics_skips_garbage():
    assert parse_ics("not a calendar", "Asia/Kolkata") == []
