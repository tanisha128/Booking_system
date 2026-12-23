from collections.abc import Callable
from typing import Any

import pytest

from receptionist.core.config import Environment, Settings

SettingsFactory = Callable[..., Settings]


@pytest.fixture
def make_settings() -> SettingsFactory:
    """Build Settings without reading the developer's .env or environment."""

    def factory(**overrides: Any) -> Settings:
        values: dict[str, Any] = {
            "app_env": Environment.TEST,
            "log_json": True,
            "postgres_user": "owner",
            "postgres_password": "owner-pw",
            "app_db_user": "app",
            "app_db_password": "app-pw",
            "redis_url": "redis://localhost:6379/0",
            "jwt_secret": "unit-test-signing-key-at-least-32-chars",
            **overrides,
        }
        return Settings(_env_file=None, **values)

    return factory
