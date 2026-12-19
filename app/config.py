from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="KP_", extra="ignore")

    env: str = "dev"
    secret_key: str = "dev-secret-change-me"
    database_url: str = "sqlite:///./data/kognitpod.db"
    data_dir: str = "./data"
    storage: str = "local"  # "local" = files on disk; "db" = photos/audio kept in the database (use this on hosts without a disk)
    cors_origins: str = "*"
    access_token_minutes: int = 60 * 24 * 7
    default_timezone: str = "Asia/Kolkata"

    # upload limits
    max_chunk_bytes: int = 25 * 1024 * 1024
    max_image_bytes: int = 8 * 1024 * 1024

    # speech to text
    asr_provider: str = "mock"  # mock | openai | faster_whisper
    asr_base_url: str = "https://api.openai.com/v1"
    asr_api_key: str = ""
    asr_model: str = "whisper-1"
    whisper_size: str = "small"

    # llm
    llm_provider: str = "mock"  # mock | anthropic | openai
    llm_api_key: str = ""
    llm_model: str = "claude-sonnet-5-5"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_timeout_s: float = 120.0

    # pipeline
    transcript_direct_limit_chars: int = 24000  # above this, notes are built map-reduce
    error_check_limit_chars: int = 40000

    # privacy
    default_keep_audio: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
