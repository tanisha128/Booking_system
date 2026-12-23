"""Real Postgres 16 and Redis for integration tests.

By default both run in throwaway containers via testcontainers. To reuse
servers you already have (no Docker), set:
    TEST_POSTGRES_ADMIN_URL=postgresql://<superuser>:<pw>@host:port/<empty_db>
    TEST_REDIS_URL=redis://host:port/<db>
Without Docker or those variables the tests are skipped, unless
INTEGRATION_REQUIRED=1 (set in CI), in which case they fail.
"""

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx2
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import URL, Connection, make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from receptionist.core.config import Environment, Settings
from receptionist.core.db import create_engine, create_session_factory
from receptionist.main import create_app

POSTGRES_IMAGE = "postgres:16-alpine"
REDIS_IMAGE = "redis:7-alpine"
APP_DB_USER = "receptionist_app_test"
APP_DB_PASSWORD = "app-test-pw"
JWT_SECRET = "integration-test-signing-key-at-least-32-chars"
BACKEND_DIR = Path(__file__).resolve().parents[2]
# Concurrency tests hold one connection per task; the pool must be at least that wide.
APP_POOL_SIZE = 30

_INTEGRATION_DIR = Path(__file__).parent


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if _INTEGRATION_DIR in item.path.parents:
            item.add_marker(pytest.mark.integration)


def _docker_available() -> bool:
    try:
        import docker

        docker.from_env().ping()
    except Exception:
        return False
    return True


@pytest.fixture(scope="session")
def _services_available() -> None:
    have_overrides = "TEST_POSTGRES_ADMIN_URL" in os.environ and "TEST_REDIS_URL" in os.environ
    if have_overrides or _docker_available():
        return
    reason = "Docker unavailable and TEST_POSTGRES_ADMIN_URL/TEST_REDIS_URL not set"
    if os.environ.get("INTEGRATION_REQUIRED") == "1":
        pytest.fail(reason)
    pytest.skip(reason)


@pytest.fixture(scope="session")
def postgres_admin_url(_services_available: None) -> Iterator[URL]:
    """Superuser URL for an empty database."""
    if override := os.environ.get("TEST_POSTGRES_ADMIN_URL"):
        yield make_url(override).set(drivername="postgresql+asyncpg")
        return
    from testcontainers.postgres import PostgresContainer

    with PostgresContainer(POSTGRES_IMAGE, driver=None) as container:
        url = make_url(container.get_connection_url())
        yield url.set(drivername="postgresql+asyncpg")


@pytest.fixture(scope="session")
def redis_url(_services_available: None) -> Iterator[str]:
    if override := os.environ.get("TEST_REDIS_URL"):
        yield override
        return
    from testcontainers.redis import RedisContainer

    with RedisContainer(REDIS_IMAGE) as container:
        host = container.get_container_host_ip()
        yield f"redis://{host}:{container.get_exposed_port(6379)}/0"


@pytest.fixture(scope="session")
async def _app_role(postgres_admin_url: URL) -> None:
    """Mirror of infra/postgres/init/01-app-role.sh: a non-owner role subject to RLS."""
    engine = create_async_engine(postgres_admin_url, poolclass=NullPool)
    owner = postgres_admin_url.username
    async with engine.begin() as conn:
        exists = await conn.scalar(
            text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": APP_DB_USER}
        )
        if not exists:
            await conn.execute(
                text(
                    f"CREATE ROLE \"{APP_DB_USER}\" LOGIN PASSWORD '{APP_DB_PASSWORD}' "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
                )
            )
        await conn.execute(text(f'GRANT USAGE ON SCHEMA public TO "{APP_DB_USER}"'))
        await conn.execute(
            text(
                f'ALTER DEFAULT PRIVILEGES FOR ROLE "{owner}" IN SCHEMA public '
                f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO "{APP_DB_USER}"'
            )
        )
        await conn.execute(
            text(
                f'ALTER DEFAULT PRIVILEGES FOR ROLE "{owner}" IN SCHEMA public '
                f'GRANT USAGE, SELECT ON SEQUENCES TO "{APP_DB_USER}"'
            )
        )
    await engine.dispose()


@pytest.fixture(scope="session")
def integration_settings(postgres_admin_url: URL, redis_url: str, _app_role: None) -> Settings:
    assert postgres_admin_url.username
    assert postgres_admin_url.password
    return Settings(
        _env_file=None,
        app_env=Environment.TEST,
        postgres_host=postgres_admin_url.host,
        postgres_port=postgres_admin_url.port,
        postgres_db=postgres_admin_url.database,
        postgres_user=postgres_admin_url.username,
        postgres_password=postgres_admin_url.password,
        app_db_user=APP_DB_USER,
        app_db_password=APP_DB_PASSWORD,
        redis_url=redis_url,
        jwt_secret=JWT_SECRET,
    )


def alembic_config(connection: Connection) -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.attributes["connection"] = connection
    config.attributes["skip_logging_config"] = True
    return config


async def run_alembic(engine: AsyncEngine, *commands: tuple[str, str]) -> None:
    """Run `("upgrade", "head")`-style alembic commands on one owner connection."""

    def _run(connection: Connection) -> None:
        config = alembic_config(connection)
        for name, revision in commands:
            getattr(command, name)(config, revision)

    async with engine.begin() as conn:
        await conn.run_sync(_run)


@pytest.fixture(scope="session")
async def owner_engine(integration_settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(integration_settings.migrations_database_url, poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
async def migrated(owner_engine: AsyncEngine) -> None:
    await run_alembic(owner_engine, ("upgrade", "head"))


@pytest.fixture(scope="session")
async def app_engine(integration_settings: Settings, migrated: None) -> AsyncIterator[AsyncEngine]:
    """Engine for the runtime role, exactly as the API builds it (RLS applies)."""
    settings = integration_settings.model_copy(
        update={"db_pool_size": APP_POOL_SIZE, "db_pool_max_overflow": 0}
    )
    engine = create_engine(settings)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
def app_sessions(app_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return create_session_factory(app_engine)


@pytest.fixture
async def scratch_database(postgres_admin_url: URL) -> AsyncIterator[AsyncEngine]:
    """Owner engine on a brand-new empty database, dropped afterwards.

    For tests that tear the schema down, so they cannot disturb shared data.
    """
    name = f"scratch_{uuid.uuid4().hex[:12]}"
    admin = create_async_engine(
        postgres_admin_url, poolclass=NullPool, isolation_level="AUTOCOMMIT"
    )
    async with admin.connect() as conn:
        await conn.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_async_engine(postgres_admin_url.set(database=name), poolclass=NullPool)
    try:
        yield engine
    finally:
        await engine.dispose()
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        await admin.dispose()


@pytest.fixture(scope="session")
async def api(integration_settings: Settings, migrated: None) -> AsyncIterator[httpx2.AsyncClient]:
    """The real ASGI app, in this event loop, so requests can truly run concurrently."""
    settings = integration_settings.model_copy(
        update={"db_pool_size": APP_POOL_SIZE, "db_pool_max_overflow": 0}
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
