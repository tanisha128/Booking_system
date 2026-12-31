"""Application settings, read once from environment variables.

A single `.env` file at the repository root is shared by Docker Compose and by
processes run directly on the host. Real environment variables always win over
the file, so containers can override hosts (e.g. POSTGRES_HOST=postgres).
"""

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

# backend/src/receptionist/core/config.py -> repository root
_REPO_ROOT_ENV_FILE = Path(__file__).resolve().parents[4] / ".env"
_PLACEHOLDER_SECRET_PREFIX = "change-me"  # noqa: S105  # marker, not a secret


class Environment(StrEnum):
    DEV = "dev"
    TEST = "test"
    PROD = "prod"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_REPO_ROOT_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Environment = Environment.DEV
    app_name: str = "receptionist"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_json: bool = True

    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "receptionist"
    # Schema owner: used only by Alembic. Owners bypass row-level security.
    postgres_user: str
    postgres_password: SecretStr
    # Runtime role: NOSUPERUSER NOBYPASSRLS, so RLS policies always apply to it.
    app_db_user: str
    app_db_password: SecretStr

    db_pool_size: int = Field(default=10, ge=1)
    db_pool_max_overflow: int = Field(default=5, ge=0)
    # Hard ceiling per statement; agent tool calls have a ~300ms budget overall.
    db_statement_timeout_ms: int = Field(default=2000, ge=1)

    redis_url: SecretStr

    jwt_secret: SecretStr = Field(min_length=32)
    jwt_ttl_minutes: int = Field(default=60, ge=1)

    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "bonsai-2:9b"
    # Generous: a CPU can need over a minute to load a model and read its prompt.
    llm_timeout_seconds: float = Field(default=180, gt=0)

    # Ollama is free and needs no account, so it stays the default.
    llm_provider: Literal["ollama", "groq"] = "ollama"
    groq_api_key: SecretStr | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_model: str = "openai/gpt-oss-20b"
    groq_timeout_seconds: float = Field(default=30, gt=0)
    # How long a caller may be kept waiting for a per-minute limit to clear.
    groq_rate_limit_wait_seconds: float = Field(default=20, ge=0)

    # Local speech. Off unless asked for, because the models are large.
    voice_enabled: bool = False
    voice_model_dir: str = ".voice_models"
    stt_model: str = "base.en"
    # "groq" sends the caller's voice to Groq: more accurate, and the local model still answers
    # if Groq fails. Local is the default, so development stays free and private.
    stt_provider: Literal["local", "groq"] = "local"
    groq_stt_model: str = "whisper-large-v3-turbo"
    groq_stt_timeout_seconds: float = Field(default=8, gt=0)
    stt_threads: int = Field(default=4, ge=1)
    tts_voice: str = "en_US-lessac-medium"
    # How long a pause means the caller has finished. Shorter is snappier but cuts people off.
    voice_end_silence_ms: int = Field(default=600, ge=100)
    voice_max_concurrent_calls: int = Field(default=2, ge=1)

    # Text messages to patients. "outbox" keeps them in the dashboard without sending them, so
    # nothing reaches a real phone until one is connected. "android" sends them from an Android
    # phone running the free SMS Gateway for Android app.
    sms_provider: Literal["outbox", "android"] = "outbox"
    # The app's address: http://<the phone's Wi-Fi IP>:8080 for its local server, or
    # https://api.sms-gate.app/3rdparty/v1 for its cloud server.
    android_sms_url: str | None = None
    android_sms_username: str | None = None
    android_sms_password: SecretStr | None = None
    sms_timeout_seconds: float = Field(default=10, gt=0)

    # Guest visits: "Try as guest" gives each visitor their own sample clinic with made-up
    # data, deleted after GUEST_HOURS. The limits keep one visitor from filling the database
    # or using up the AI allowance that test calls share with the real clinics.
    guest_mode: bool = True
    guest_hours: int = Field(default=24, ge=1, le=24 * 7)
    guest_clinics_max: int = Field(default=100, ge=1)  # alive at once, across all visitors
    guest_clinics_per_ip_per_hour: int = Field(default=5, ge=1)
    guest_test_calls_per_day: int = Field(default=5, ge=0)  # across all guests together

    @model_validator(mode="after")
    def _require_the_phone_for_android_sms(self) -> Self:
        if self.sms_provider != "android":
            return self
        password = self.android_sms_password.get_secret_value() if self.android_sms_password else ""
        if not (self.android_sms_url and self.android_sms_username and password):
            raise ValueError(
                "SMS_PROVIDER=android needs ANDROID_SMS_URL, ANDROID_SMS_USERNAME and "
                "ANDROID_SMS_PASSWORD"
            )
        return self

    @model_validator(mode="after")
    def _require_a_key_for_groq(self) -> Self:
        key = self.groq_api_key.get_secret_value() if self.groq_api_key else ""
        if self.llm_provider == "groq" and not key:
            raise ValueError("LLM_PROVIDER=groq needs GROQ_API_KEY")
        if self.stt_provider == "groq" and not key:
            raise ValueError("STT_PROVIDER=groq needs GROQ_API_KEY")
        return self

    @model_validator(mode="after")
    def _reject_placeholder_secrets_in_prod(self) -> Self:
        if self.app_env is not Environment.PROD:
            return self
        secrets = {
            "POSTGRES_PASSWORD": self.postgres_password,
            "APP_DB_PASSWORD": self.app_db_password,
            "JWT_SECRET": self.jwt_secret,
        }
        placeholders = [
            name
            for name, value in secrets.items()
            if value.get_secret_value().startswith(_PLACEHOLDER_SECRET_PREFIX)
        ]
        if placeholders:
            raise ValueError(f"placeholder secrets are not allowed in prod: {placeholders}")
        return self

    @property
    def app_database_url(self) -> URL:
        return self._database_url(self.app_db_user, self.app_db_password)

    @property
    def migrations_database_url(self) -> URL:
        return self._database_url(self.postgres_user, self.postgres_password)

    def _database_url(self, user: str, password: SecretStr) -> URL:
        # URL.create escapes special characters in credentials for us.
        return URL.create(
            drivername="postgresql+asyncpg",
            username=user,
            password=password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


@lru_cache
def get_settings() -> Settings:
    """Process-wide settings. Tests should build `Settings(...)` explicitly instead."""
    return Settings()  # required fields come from the environment
