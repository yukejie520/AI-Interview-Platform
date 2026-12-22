"""Application settings loaded from environment / .env (prefix ZHIMIAN_)."""
from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ZHIMIAN_",
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "知面 ZHIMIAN Backend"
    app_version: str = "0.2.0"
    env: str = "dev"
    debug: bool = False

    database_url: str = f"sqlite:///{(BACKEND_DIR / 'data' / 'zhimian.db').as_posix()}"
    data_dir: Path = BACKEND_DIR / "data"
    question_bank_path: Path = BACKEND_DIR.parent / "data" / "raw" / "知面_题库.xlsx"

    # Security
    secret_key: str = "zhimian-dev-secret-change-me"
    internal_token: str = "zhimian-internal-dev-token"
    guest_cookie_name: str = "zhimian_guest"
    guest_ttl_seconds: int = 7 * 24 * 3600
    guest_rate_limit_per_minute: int = 30
    allowed_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:4173",
        "http://127.0.0.1:4173",
    ]
    enforce_origin_check: bool = True

    # Idempotency
    require_idempotency_key: bool = True
    idempotency_ttl_seconds: int = 24 * 3600

    # Worker
    worker_enabled: bool = True
    worker_poll_interval: float = 0.2
    worker_lease_seconds: float = 120.0
    worker_heartbeat_interval_seconds: float = 15.0
    worker_heartbeat_retry_delay_seconds: float = 1.0
    worker_heartbeat_max_failures: int = 3
    worker_heartbeat_safety_margin_seconds: float = 15.0
    worker_heartbeat_sqlite_busy_timeout_ms: int = 2000
    worker_heartbeat_shutdown_timeout_seconds: float = 15.0
    generation_max_attempts: int = 1          # C5 is the explicit user retry path
    transcription_max_attempts: int = 2
    report_max_attempts: int = 2

    # SSE polling resource (dedicated bounded thread pool, not the default executor)
    sse_poll_max_workers: int = 4
    sse_poll_queue_max: int = 128
    sse_poll_backoff_base_seconds: float = 0.25
    sse_poll_backoff_max_seconds: float = 2.0

    # Interview policy
    interview_total_ms: int = 20 * 60 * 1000
    max_answer_chars: int = 5000
    max_follow_ups: int = 1
    main_questions_per_session: int = 5

    # Audio
    audio_max_bytes: int = 10 * 1024 * 1024
    audio_max_duration_ms: int = 180_000
    audio_ttl_seconds: int = 1800
    confirmation_ttl_seconds: int = 600

    # LLM (OpenAI-compatible chat completions). provider: local | openai_compat
    llm_provider: str = "local"
    llm_api_base: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"
    llm_timeout_seconds: float = 30.0
    llm_max_retries: int = 1
    llm_temperature: float = 0.2

    # Embeddings. provider: local | openai_compat
    embedding_provider: str = "local"
    embedding_api_base: str = ""
    embedding_api_key: str = ""
    embedding_model: str = "text-embedding-3-small"
    embedding_dim: int = 384

    # ASR. provider: unconfigured | openai_compat
    asr_provider: str = "unconfigured"
    asr_api_base: str = ""
    asr_api_key: str = ""
    asr_model: str = "whisper-1"
    asr_timeout_seconds: float = 60.0

    # Knowledge base
    knowledge_top_k_default: int = 3
    knowledge_top_k_max: int = 5

    @property
    def audio_dir(self) -> Path:
        return self.data_dir / "audio"

    @property
    def has_llm(self) -> bool:
        return self.llm_provider != "local" and bool(self.llm_api_key)


def load_settings() -> Settings:
    return Settings()