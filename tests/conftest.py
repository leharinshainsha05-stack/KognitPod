import os
import tempfile
import time
import uuid

_tmp = tempfile.mkdtemp(prefix="kp_test_")
os.environ.update(
    {
        "KP_ENV": "dev",
        "KP_SECRET_KEY": "test-secret-key-that-is-long-enough",
        "KP_DATA_DIR": _tmp,
        "KP_DATABASE_URL": f"sqlite:///{_tmp}/test.db",
        "KP_ASR_PROVIDER": "mock",
        "KP_LLM_PROVIDER": "mock",
        "KP_DEFAULT_KEEP_AUDIO": "false",
    }
)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.providers import reset_providers  # noqa: E402
from app.providers.base import ProviderError, Transcript  # noqa: E402

PCM = b"\x00\x01" * 1600  # 0.1 s of "audio"; content is irrelevant to the mock/fake ASR


class FakeASR:
    name = "fake"

    def __init__(self, texts):
        self.texts, self.calls = list(texts), 0

    def transcribe(self, audio, filename, mime, language=None, hint=None):
        text = self.texts[self.calls % len(self.texts)]
        self.calls += 1
        return Transcript(text=text, language="en", duration_s=30.0)


class FlakyASR(FakeASR):
    """Fails the first `fail_times` calls."""

    def __init__(self, texts, fail_times):
        super().__init__(texts)
        self.fail_times = fail_times

    def transcribe(self, *a, **k):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ProviderError("upstream down")
        return super().transcribe(*a, **k)


class Account:
    def __init__(self, client, data):
        self.client = client
        self.token = data["access_token"]
        self.id = data["user"]["id"]
        self.h = {"Authorization": f"Bearer {self.token}"}

    def _hdr(self, kw):
        kw["headers"] = {**self.h, **kw.get("headers", {})}
        return kw

    def get(self, url, **kw):
        return self.client.get(url, **self._hdr(kw))

    def post(self, url, **kw):
        return self.client.post(url, **self._hdr(kw))

    def patch(self, url, **kw):
        return self.client.patch(url, **self._hdr(kw))

    def put(self, url, **kw):
        return self.client.put(url, **self._hdr(kw))

    def delete(self, url, **kw):
        return self.client.delete(url, **self._hdr(kw))


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def _fresh_providers():
    reset_providers()
    yield
    reset_providers()


@pytest.fixture
def make_user(client):
    def _make(consent=True, keep_audio=False, timezone="Asia/Kolkata"):
        r = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct-horse-battery",
                "name": "Test Student",
                "timezone": timezone,
                "consent_recording": consent,
            },
        )
        assert r.status_code == 201, r.text
        acct = Account(client, r.json())
        if keep_audio:
            assert acct.patch("/api/v1/me", json={"keep_audio": True}).status_code == 200
        return acct

    return _make


@pytest.fixture
def user(make_user):
    return make_user()


def wait_for_status(acct, session_id, want=("ready", "failed"), timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        s = acct.get(f"/api/v1/sessions/{session_id}").json()
        if s["status"] in want:
            return s
        time.sleep(0.1)
    raise AssertionError(f"session {session_id} stuck in {s['status']}")


def upload_chunks(client, headers, session_id, n=2, fmt="pcm16"):
    for i in range(n):
        r = client.post(
            f"/api/v1/sessions/{session_id}/chunks",
            params={"seq": i, "fmt": fmt},
            content=PCM,
            headers={**headers, "content-type": "application/octet-stream"},
        )
        assert r.status_code == 201, r.text
