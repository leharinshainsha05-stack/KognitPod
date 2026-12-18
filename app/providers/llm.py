import base64

import httpx
from pydantic import BaseModel, ValidationError

from ..config import get_settings
from .base import ProviderError, parse_json_loose, post_with_retry
from .prompts import build_prompt


class AnthropicLLM:
    name = "anthropic"

    def __init__(self, api_key: str, model: str, timeout: float):
        if not api_key:
            raise ProviderError("KP_LLM_API_KEY is not set")
        self.model = model
        self.client = httpx.Client(timeout=timeout)
        self.headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

    def complete(self, system, user, images=None, max_tokens=4096) -> str:
        content: list[dict] = []
        for data, mime in images or []:
            content.append(
                {"type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(data).decode()}}
            )
        content.append({"type": "text", "text": user})
        body = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": content}],
        }
        r = post_with_retry(self.client, "https://api.anthropic.com/v1/messages", headers=self.headers, json=body)
        blocks = r.json().get("content", [])
        return "".join(b.get("text", "") for b in blocks if b.get("type") == "text")


class OpenAICompatLLM:
    """OpenAI, Gemini (OpenAI-compatible endpoint), Groq, OpenRouter, Ollama... anything with /chat/completions."""

    name = "openai"

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float):
        if not api_key:
            raise ProviderError("KP_LLM_API_KEY is not set")
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self.client = httpx.Client(timeout=timeout)
        self.headers = {"Authorization": f"Bearer {api_key}", "content-type": "application/json"}

    def complete(self, system, user, images=None, max_tokens=4096) -> str:
        parts: list[dict] = [{"type": "text", "text": user}]
        for data, mime in images or []:
            parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}})
        body = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": parts}],
        }
        r = post_with_retry(self.client, self.url, headers=self.headers, json=body)
        choices = r.json().get("choices") or []
        if not choices:
            raise ProviderError("LLM returned no choices")
        return choices[0].get("message", {}).get("content") or ""


class LLMClient:
    """Task-level wrapper: builds the prompt, calls the provider, validates the JSON, retries once on bad output."""

    def __init__(self, provider):
        self.provider = provider
        self.model = getattr(provider, "model", "mock")

    def run(self, task: str, payload: dict, out_model: type[BaseModel], images=None, max_tokens: int = 4096):
        if hasattr(self.provider, "run_task"):  # mock provider: no text round-trip
            return out_model.model_validate(self.provider.run_task(task, payload))
        system, user = build_prompt(task, payload)
        err: Exception | None = None
        for attempt in range(2):
            prompt = user if attempt == 0 else f"{user}\n\nYour previous reply was invalid ({err}). Reply again with ONLY the JSON object."
            text = self.provider.complete(system, prompt, images=images, max_tokens=max_tokens)
            try:
                return out_model.model_validate(parse_json_loose(text))
            except (ValueError, ValidationError) as e:
                err = e
        raise ProviderError(f"LLM did not return valid JSON for task '{task}': {err}")


def build_llm() -> LLMClient:
    from .mock import MockLLM

    s = get_settings()
    if s.llm_provider == "mock":
        return LLMClient(MockLLM())
    if s.llm_provider == "anthropic":
        return LLMClient(AnthropicLLM(s.llm_api_key, s.llm_model, s.llm_timeout_s))
    if s.llm_provider == "openai":
        return LLMClient(OpenAICompatLLM(s.llm_base_url, s.llm_api_key, s.llm_model, s.llm_timeout_s))
    raise ProviderError(f"unknown KP_LLM_PROVIDER {s.llm_provider!r}")
