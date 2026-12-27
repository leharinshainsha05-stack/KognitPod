import os
import tempfile

import httpx

from ..config import get_settings
from .base import ProviderError, Transcript, post_with_retry


class MockASR:
    """Deterministic fake so the whole pipeline can be developed and demoed without any API key."""

    name = "mock"

    def transcribe(self, audio, filename, mime, language=None, hint=None) -> Transcript:
        return Transcript(
            text=f"This is a mock transcript for an audio chunk of {len(audio)} bytes.",
            language=language or "en",
            duration_s=None,
            segments=[],
        )


class OpenAICompatASR:
    """Works with OpenAI, Groq and anything exposing POST {base}/audio/transcriptions."""

    name = "openai"

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 180.0):
        if not api_key:
            raise ProviderError("KP_ASR_API_KEY is not set")
        self.url = base_url.rstrip("/") + "/audio/transcriptions"
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.model = model
        self.client = httpx.Client(timeout=timeout)

    def transcribe(self, audio, filename, mime, language=None, hint=None) -> Transcript:
        data = {"model": self.model, "response_format": "verbose_json"}
        if language:
            data["language"] = language
        clean_hint = (hint or "").strip()
        if clean_hint:
            data["prompt"] = clean_hint[:800]  # biases spelling of subject-specific terms
        try:
            r = post_with_retry(
                self.client, self.url, headers=self.headers, data=data, files={"file": (filename, audio, mime)}
            )
        except ProviderError as e:
            if "response_format" not in str(e):
                raise
            data["response_format"] = "json"  # some models only support plain json
            r = post_with_retry(
                self.client, self.url, headers=self.headers, data=data, files={"file": (filename, audio, mime)}
            )
        j = r.json()
        segs = []
        for s in j.get("segments") or []:
            text = (s.get("text") or "").strip()
            if not text:
                continue
            segs.append({"start": s.get("start"), "end": s.get("end"), "text": text})
        transcript_text = " ".join(s["text"] for s in segs).strip() if segs else (j.get("text") or "").strip()
        return Transcript(
            text=transcript_text,
            language=j.get("language"),
            duration_s=j.get("duration"),
            segments=segs,
        )


class FasterWhisperASR:
    """Local transcription on CPU/GPU. Needs `pip install faster-whisper`; downloads the model on first use."""

    name = "faster_whisper"

    def __init__(self, size: str):
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:  # pragma: no cover
            raise ProviderError("faster-whisper is not installed (pip install faster-whisper)") from e
        self.model = WhisperModel(size, device="auto", compute_type="int8")

    def transcribe(self, audio, filename, mime, language=None, hint=None) -> Transcript:  # pragma: no cover
        suffix = os.path.splitext(filename)[1] or ".wav"
        clean_hint = (hint or "").strip() or None
        with tempfile.TemporaryDirectory(prefix="kp_asr_") as tmpdir:
            path = os.path.join(tmpdir, f"input{suffix}")
            with open(path, "wb") as f:
                f.write(audio)
            segments, info = self.model.transcribe(
                path,
                language=language,
                initial_prompt=clean_hint,
                vad_filter=True,
            )
            segs = []
            for s in segments:
                text = (s.text or "").strip()
                if not text:
                    continue
                segs.append({"start": s.start, "end": s.end, "text": text})
        return Transcript(
            text=" ".join(s["text"] for s in segs).strip(),
            language=info.language,
            duration_s=info.duration,
            segments=segs,
        )


def build_asr():
    s = get_settings()
    if s.asr_provider == "mock":
        return MockASR()
    if s.asr_provider == "openai":
        return OpenAICompatASR(s.asr_base_url, s.asr_api_key, s.asr_model)
    if s.asr_provider == "faster_whisper":
        return FasterWhisperASR(s.whisper_size)
    raise ProviderError(f"unknown KP_ASR_PROVIDER {s.asr_provider!r}")