"""The app and worker against real Postgres and Redis."""

from arq import create_pool
from arq.connections import RedisSettings
from arq.worker import Worker, func
from fastapi.testclient import TestClient

from receptionist.core.config import Settings
from receptionist.main import create_app


def test_readiness_with_real_services(integration_settings: Settings) -> None:
    with TestClient(create_app(integration_settings)) as client:
        response = client.get("/readyz")

    assert response.status_code == 200
    assert response.json()["checks"] == {"database": "ok", "redis": "ok"}


def test_readiness_fails_when_database_is_unreachable(integration_settings: Settings) -> None:
    broken = integration_settings.model_copy(update={"postgres_port": 1})

    with TestClient(create_app(broken)) as client:
        response = client.get("/readyz")

    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "failed", "redis": "ok"}


async def test_worker_runs_enqueued_job(integration_settings: Settings) -> None:
    redis_settings = RedisSettings.from_dsn(integration_settings.redis_url.get_secret_value())
    pool = await create_pool(redis_settings)
    try:
        job = await pool.enqueue_job("ping")
        assert job is not None
        worker = Worker(
            functions=[func("receptionist.jobs.system.ping", name="ping")],
            redis_settings=redis_settings,
            burst=True,
            poll_delay=0,
        )
        await worker.main()
        await worker.close()

        assert await job.result(timeout=5) == "pong"
    finally:
        await pool.aclose()
