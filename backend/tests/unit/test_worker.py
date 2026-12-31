import importlib

import pytest

from receptionist.core.config import get_settings
from receptionist.jobs.system import ping


async def test_ping_job() -> None:
    assert await ping({}) == "pong"


def test_worker_settings_load_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "POSTGRES_USER": "owner",
        "POSTGRES_PASSWORD": "pw",
        "APP_DB_USER": "app",
        "APP_DB_PASSWORD": "pw",
        "REDIS_URL": "redis://cache:6380/2",
        "JWT_SECRET": "environment-signing-key-at-least-32-chars",
    }.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    try:
        worker = importlib.import_module("receptionist.worker")
        worker = importlib.reload(worker)
    finally:
        get_settings.cache_clear()

    settings = worker.WorkerSettings
    assert ping in settings.functions
    assert [job.name for job in settings.cron_jobs] == [
        "cron:expire_holds",
        "cron:send_messages",
        "cron:queue_reminders",
        "cron:remove_guest_clinics",
    ]
    assert (settings.redis_settings.host, settings.redis_settings.port) == ("cache", 6380)
    assert settings.redis_settings.database == 2
