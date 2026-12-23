import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from receptionist.core.config import Settings
from receptionist.core.db import create_engine, create_session_factory, set_tenant_context


@pytest.fixture
async def app_engine(integration_settings: Settings) -> AsyncIterator[AsyncEngine]:
    # One pooled connection, so consecutive sessions provably reuse it.
    settings = integration_settings.model_copy(
        update={"db_pool_size": 1, "db_pool_max_overflow": 0}
    )
    engine = create_engine(settings)
    yield engine
    await engine.dispose()


async def test_app_role_is_subject_to_rls(app_engine: AsyncEngine) -> None:
    async with app_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
            )
        ).one()

    assert tuple(row) == (False, False)


async def test_tenant_context_does_not_leak_across_transactions(app_engine: AsyncEngine) -> None:
    tenant_id = uuid.uuid4()
    sessions = create_session_factory(app_engine)
    current = text("SELECT current_setting('app.tenant_id', true)")

    async with sessions() as session, session.begin():
        await set_tenant_context(session, tenant_id)
        assert await session.scalar(current) == str(tenant_id)

    async with sessions() as session, session.begin():
        assert await session.scalar(current) in (None, "")


async def test_statement_timeout_is_applied(app_engine: AsyncEngine) -> None:
    async with app_engine.connect() as conn:
        assert await conn.scalar(text("SHOW statement_timeout")) == "2s"
