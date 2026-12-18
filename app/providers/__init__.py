"""Provider factory. Tests (or a future plugin) can swap providers with set_providers()."""
from .asr import build_asr
from .llm import LLMClient, build_llm

_asr = None
_llm: LLMClient | None = None


def get_asr():
    global _asr
    if _asr is None:
        _asr = build_asr()
    return _asr


def get_llm() -> LLMClient:
    global _llm
    if _llm is None:
        _llm = build_llm()
    return _llm


def set_providers(asr=None, llm=None) -> None:
    """Override providers. `llm` may be an LLMClient or a raw provider (it is wrapped)."""
    global _asr, _llm
    if asr is not None:
        _asr = asr
    if llm is not None:
        _llm = llm if isinstance(llm, LLMClient) else LLMClient(llm)


def reset_providers() -> None:
    global _asr, _llm
    _asr, _llm = None, None
