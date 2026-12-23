import uuid
from datetime import UTC, datetime

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine

from receptionist.core.db import Base, import_all_models
from tests.integration.conftest import run_alembic

_LEFTOVERS = """
SELECT 'table ' || tablename FROM pg_tables
 WHERE schemaname = 'public' AND tablename <> 'alembic_version'
UNION ALL
SELECT 'function ' || proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace
UNION ALL
SELECT 'extension ' || extname FROM pg_extension WHERE extname <> 'plpgsql'
"""


async def test_upgrade_downgrade_roundtrip(scratch_database: AsyncEngine) -> None:
    await run_alembic(scratch_database, ("upgrade", "head"), ("downgrade", "base"))
    async with scratch_database.connect() as conn:
        leftovers = (await conn.execute(text(_LEFTOVERS))).scalars().all()
    assert leftovers == []

    await run_alembic(scratch_database, ("upgrade", "head"))


async def test_models_match_migrations(owner_engine: AsyncEngine, migrated: None) -> None:
    """Guards against schema drift: models changed without a migration (or vice versa)."""
    import_all_models()

    def _diff(connection: Connection) -> list[object]:
        return list(compare_metadata(MigrationContext.configure(connection), Base.metadata))

    async with owner_engine.connect() as conn:
        diff = await conn.run_sync(_diff)

    assert diff == []


async def test_bookings_keep_the_real_names_they_already_showed(
    scratch_database: AsyncEngine,
) -> None:
    """Names saved by mistake are left empty, so the customer's next answer puts them right."""
    await run_alembic(scratch_database, ("upgrade", "0005"))
    async with scratch_database.begin() as conn:
        tenant, staff, service = (uuid.uuid4() for _ in range(3))
        ids = {"t": tenant, "s": staff, "v": service}
        for statement in (
            "INSERT INTO tenants (id, name, timezone) VALUES (:t, 'Sunrise Clinic', 'UTC')",
            "INSERT INTO staff (id, tenant_id, display_name) VALUES (:s, :t, 'Dr. Rao')",
            "INSERT INTO services (id, tenant_id, name, duration_minutes) "
            "VALUES (:v, :t, 'Consultation', 30)",
        ):
            used = {key: value for key, value in ids.items() if f":{key}" in statement}
            await conn.execute(text(statement), used)
        for hour, name in enumerate(("Tanisha", "sunrise clinic", "Unknown", None)):
            customer = uuid.uuid4()
            await conn.execute(
                text(
                    "INSERT INTO customers (id, tenant_id, phone_e164, name) "
                    "VALUES (:c, :t, :phone, :name)"
                ),
                {"c": customer, "t": tenant, "phone": f"+91900000000{hour}", "name": name},
            )
            await conn.execute(
                text(
                    "INSERT INTO bookings "
                    "(id, tenant_id, staff_id, service_id, customer_id, during, status, source) "
                    "VALUES (:b, :t, :s, :v, :c, tstzrange(:start, :end), 'confirmed', 'agent')"
                ),
                {
                    **ids,
                    "b": uuid.uuid4(),
                    "c": customer,
                    "start": datetime(2030, 1, 7, hour, tzinfo=UTC),
                    "end": datetime(2030, 1, 7, hour, 30, tzinfo=UTC),
                },
            )

    await run_alembic(scratch_database, ("upgrade", "head"))

    async with scratch_database.connect() as conn:
        names = await conn.scalars(text("SELECT customer_name FROM bookings ORDER BY starts_at"))
        assert list(names) == ["Tanisha", None, None, None]
