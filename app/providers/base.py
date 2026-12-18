import json
import re
import time
from dataclasses import dataclass, field
from typing import Protocol

import httpx


class ProviderError(RuntimeError):
    """An upstream ASR/LLM call failed. The message never contains API keys."""


@dataclass
class Transcript:
    text: str
    language: str | None = None
    duration_s: float | None = None
    segments: list[dict] = field(default_factory=list)


class ASRProvider(Protocol):
    name: str

    def transcribe(
        self, audio: bytes, filename: str, mime: str, language: str | None = None, hint: str | None = None
    ) -> Transcript: ...


class LLMProvider(Protocol):
    name: str
    model: str

    def complete(
        self,
        system: str,
        user: str,
        images: list[tuple[bytes, str]] | None = None,
        max_tokens: int = 4096,
    ) -> str: ...


def post_with_retry(client: httpx.Client, url: str, *, attempts: int = 3, **kwargs) -> httpx.Response:
    """POST with exponential backoff on 429/5xx and network errors."""
    last: Exception | None = None
    for i in range(attempts):
        try:
            r = client.post(url, **kwargs)
            if r.status_code < 400:
                return r
            if r.status_code in (429, 500, 502, 503, 504) and i < attempts - 1:
                delay = float(r.headers.get("retry-after", 2**i))
                time.sleep(min(delay, 20))
                continue
            raise ProviderError(f"{url.split('?')[0]} returned HTTP {r.status_code}: {r.text[:300]}")
        except httpx.HTTPError as e:
            last = e
            if i < attempts - 1:
                time.sleep(2**i)
                continue
    raise ProviderError(f"network error calling {url.split('?')[0]}: {last}")


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)


def parse_json_loose(text: str) -> dict:
    """LLMs sometimes wrap JSON in code fences or add a sentence around it."""
    text = text.strip()
    text = _FENCE.sub("", text).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("no JSON object found in model reply")
        data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("model reply was not a JSON object")
    return data
