from typing import Any

import pytest
from pydantic import ValidationError

from receptionist.core.config import Environment, Settings
from receptionist.integrations.llm.factory import create_llm_client
from receptionist.integrations.llm.groq import GroqClient
from receptionist.integrations.llm.ollama import OllamaClient
from tests.conftest import SettingsFactory


def test_database_urls_use_separate_roles(make_settings: SettingsFactory) -> None:
    settings = make_settings(postgres_host="db", postgres_port=5433, postgres_db="rx")

    assert settings.app_database_url.username == "app"
    assert settings.migrations_database_url.username == "owner"
    assert settings.app_database_url.drivername == "postgresql+asyncpg"
    assert (settings.app_database_url.host, settings.app_database_url.port) == ("db", 5433)
    assert settings.app_database_url.database == "rx"


def test_password_with_special_characters_is_escaped(make_settings: SettingsFactory) -> None:
    settings = make_settings(app_db_password="p@ss:w/rd%")

    rendered = settings.app_database_url.render_as_string(hide_password=False)

    assert "p%40ss%3Aw%2Frd%25@" in rendered


def test_secrets_are_masked_in_repr(make_settings: SettingsFactory) -> None:
    settings = make_settings(app_db_password="super-secret")

    assert "super-secret" not in repr(settings)
    assert "super-secret" not in str(settings.app_database_url)


def test_prod_rejects_placeholder_secrets(make_settings: SettingsFactory) -> None:
    with pytest.raises(ValidationError, match="APP_DB_PASSWORD"):
        make_settings(app_env=Environment.PROD, app_db_password="change-me-app")


def test_prod_accepts_real_secrets(make_settings: SettingsFactory) -> None:
    settings = make_settings(app_env=Environment.PROD)

    assert settings.app_env is Environment.PROD


def test_reads_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "POSTGRES_USER": "owner",
        "POSTGRES_PASSWORD": "pw",
        "APP_DB_USER": "app",
        "APP_DB_PASSWORD": "pw",
        "REDIS_URL": "redis://cache:6379/1",
        "JWT_SECRET": "environment-signing-key-at-least-32-chars",
        "LOG_LEVEL": "DEBUG",
    }.items():
        monkeypatch.setenv(name, value)

    settings = Settings(_env_file=None)

    assert settings.log_level == "DEBUG"
    assert settings.redis_url.get_secret_value() == "redis://cache:6379/1"


def test_rejects_unknown_log_level(make_settings: SettingsFactory) -> None:
    with pytest.raises(ValidationError):
        make_settings(log_level="LOUD")


def _llm_settings(**values: Any) -> Settings:
    return Settings(
        _env_file=None,
        postgres_user="owner",
        postgres_password="pw",
        app_db_user="app",
        app_db_password="pw",
        redis_url="redis://localhost:6379/0",
        jwt_secret="x" * 32,
        **values,
    )


def test_the_default_model_provider_is_the_free_local_one() -> None:
    settings = _llm_settings()

    assert settings.llm_provider == "ollama"
    assert isinstance(create_llm_client(settings), OllamaClient)


@pytest.mark.parametrize("key", [{}, {"groq_api_key": ""}], ids=["missing", "left-blank"])
def test_groq_needs_a_key(key: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="GROQ_API_KEY"):
        _llm_settings(llm_provider="groq", **key)


def test_groq_is_used_when_chosen_and_its_key_stays_hidden() -> None:
    settings = _llm_settings(llm_provider="groq", groq_api_key="gsk_secret_value")

    assert isinstance(create_llm_client(settings), GroqClient)
    assert "gsk_secret_value" not in repr(settings)


def test_a_key_alone_does_not_switch_provider() -> None:
    settings = _llm_settings(groq_api_key="gsk_secret_value")

    assert isinstance(create_llm_client(settings), OllamaClient)


def test_groq_speech_recognition_needs_a_key() -> None:
    with pytest.raises(ValidationError, match="STT_PROVIDER=groq needs GROQ_API_KEY"):
        _llm_settings(stt_provider="groq")


def test_speech_recognition_is_local_unless_chosen() -> None:
    from receptionist.integrations.stt.whisper import WhisperSTT
    from receptionist.modules.telephony.providers import create_voice_providers

    voice = create_voice_providers(_llm_settings(voice_enabled=True, groq_api_key="gsk_x"))

    assert voice is not None
    assert isinstance(voice.stt, WhisperSTT)
    assert voice.live_captions is True


def test_groq_speech_recognition_has_the_local_model_behind_it() -> None:
    from receptionist.integrations.stt.groq import FallbackSTT
    from receptionist.modules.telephony.providers import create_voice_providers

    settings = _llm_settings(voice_enabled=True, stt_provider="groq", groq_api_key="gsk_x")
    voice = create_voice_providers(settings)

    assert voice is not None
    assert isinstance(voice.stt, FallbackSTT)
    assert voice.live_captions is False  # each caption would use a request of the daily quota
