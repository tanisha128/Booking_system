"""Requirement 2: one tenant can never read or modify another tenant's data.

Every attempt runs as the runtime role (the one the API uses) with tenant A's
context set, against tenant B's rows. The catalog checks at the bottom keep the
guarantee true for tables added later.
"""

import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from receptionist.core.db import (
    FOREIGN_KEY_VIOLATION,
    INSUFFICIENT_PRIVILEGE,
    Base,
    import_all_models,
    tenant_transaction,
)
from receptionist.modules.calls.models import CallEvent, CallEventType
from receptionist.modules.catalog.models import Staff, StaffService
from receptionist.modules.customers.models import Customer
from receptionist.modules.messaging.models import Message, MessageKind
from receptionist.modules.scheduling.models import (
    Booking,
    BookingChangeRequest,
    BookingSource,
    ChangeRequestKind,
)
from receptionist.modules.tenancy.models import Tenant, User, UserRole
from tests.integration.factories import (
    BASE_TIME,
    SeededTenant,
    Sessions,
    adding,
    failure_sqlstate,
    random_e164,
    seed_tenant,
    slot,
)

import_all_models()
TENANT_OWNED_TABLES = sorted(
    name for name, table in Base.metadata.tables.items() if "tenant_id" in table.c
)
ALL_TABLES = ["tenants", *TENANT_OWNED_TABLES]

RowFactory = Callable[[SeededTenant, SeededTenant], Any]


def _tenant_column(table: str) -> str:
    return "id" if table == "tenants" else "tenant_id"


@pytest.fixture(scope="module")
async def tenant_a(app_sessions: Sessions) -> SeededTenant:
    return await seed_tenant(app_sessions)


@pytest.fixture(scope="module")
async def tenant_b(app_sessions: Sessions) -> SeededTenant:
    return await seed_tenant(app_sessions)


async def _owner_count(owner_engine: AsyncEngine, table: str, tenant_id: uuid.UUID) -> int:
    """Row count as the schema owner, which bypasses RLS: the ground truth."""
    async with owner_engine.connect() as conn:
        count = await conn.scalar(
            text(f"SELECT count(*) FROM {table} WHERE {_tenant_column(table)} = :t"),
            {"t": tenant_id},
        )
    return count or 0


def test_every_table_is_covered() -> None:
    assert len(ALL_TABLES) == 17


# --- Reading, changing and removing another tenant's rows -------------------------


@pytest.mark.parametrize("table", ALL_TABLES)
async def test_cannot_read_other_tenants_rows(
    table: str,
    app_sessions: Sessions,
    owner_engine: AsyncEngine,
    tenant_a: SeededTenant,
    tenant_b: SeededTenant,
) -> None:
    assert await _owner_count(owner_engine, table, tenant_b.tenant_id) > 0  # B's rows exist
    column = _tenant_column(table)

    async with tenant_transaction(app_sessions, tenant_a.tenant_id) as session:
        params = {"a": tenant_a.tenant_id}
        own = await session.scalar(
            text(f"SELECT count(*) FROM {table} WHERE {column} = :a"), params
        )
        foreign = await session.scalar(
            text(f"SELECT count(*) FROM {table} WHERE {column} <> :a"), params
        )

    assert own
    assert foreign == 0


@pytest.mark.parametrize("table", ALL_TABLES)
async def test_cannot_update_or_delete_other_tenants_rows(
    table: str,
    app_sessions: Sessions,
    owner_engine: AsyncEngine,
    tenant_a: SeededTenant,
    tenant_b: SeededTenant,
) -> None:
    before = await _owner_count(owner_engine, table, tenant_b.tenant_id)
    column = _tenant_column(table)

    async with tenant_transaction(app_sessions, tenant_a.tenant_id) as session:
        params = {"b": tenant_b.tenant_id}
        updated = await session.execute(
            text(f"UPDATE {table} SET {column} = {column} WHERE {column} = :b RETURNING 1"),
            params,
        )
        deleted = await session.execute(
            text(f"DELETE FROM {table} WHERE {column} = :b RETURNING 1"), params
        )
        assert updated.all() == []
        assert deleted.all() == []

    assert await _owner_count(owner_engine, table, tenant_b.tenant_id) == before


# --- Writing rows that belong to, or point at, another tenant ----------------------

FORGED_ROWS: dict[str, RowFactory] = {
    "tenant": lambda _a, _b: Tenant(id=uuid.uuid4(), name="Rogue", timezone="UTC"),
    "staff": lambda _a, b: Staff(tenant_id=b.tenant_id, display_name="Planted"),
    "customer": lambda _a, b: Customer(tenant_id=b.tenant_id, phone_e164=random_e164()),
    "booking": lambda _a, b: Booking(
        tenant_id=b.tenant_id,
        staff_id=b.staff_id,
        service_id=b.service_id,
        customer_id=b.customer_id,
        during=slot(BASE_TIME),
        source=BookingSource.AGENT,
    ),
    "call_event": lambda _a, b: CallEvent(
        tenant_id=b.tenant_id, call_id=b.call_id, seq=999, type=CallEventType.ERROR
    ),
}


@pytest.mark.parametrize("make_row", FORGED_ROWS.values(), ids=FORGED_ROWS.keys())
async def test_cannot_insert_rows_into_another_tenant(
    make_row: RowFactory, app_sessions: Sessions, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    action = adding(make_row(tenant_a, tenant_b))

    assert await failure_sqlstate(app_sessions, tenant_a.tenant_id, action) == (
        INSUFFICIENT_PRIVILEGE
    )


async def test_cannot_move_own_row_into_another_tenant(
    app_sessions: Sessions, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    async def move(session: AsyncSession) -> None:
        staff = Staff(tenant_id=tenant_a.tenant_id, display_name="Mover")
        await adding(staff)(session)
        await session.execute(
            text("UPDATE staff SET tenant_id = :b WHERE id = :id"),
            {"b": tenant_b.tenant_id, "id": staff.id},
        )

    assert await failure_sqlstate(app_sessions, tenant_a.tenant_id, move) == (
        INSUFFICIENT_PRIVILEGE
    )


# Rows owned by tenant A that point at tenant B's rows by id.
CROSS_REFERENCES: dict[str, RowFactory] = {
    "booking -> B's customer": lambda a, b: Booking(
        tenant_id=a.tenant_id,
        staff_id=a.staff_id,
        service_id=a.service_id,
        customer_id=b.customer_id,
        during=slot(BASE_TIME),
        source=BookingSource.AGENT,
    ),
    # Same time as B's existing booking: must fail on the FK, not reveal the overlap.
    "booking -> B's staff at B's busy time": lambda a, b: Booking(
        tenant_id=a.tenant_id,
        staff_id=b.staff_id,
        service_id=a.service_id,
        customer_id=a.customer_id,
        during=slot(BASE_TIME + timedelta(days=1)),
        source=BookingSource.AGENT,
    ),
    "call_event -> B's call": lambda a, b: CallEvent(
        tenant_id=a.tenant_id, call_id=b.call_id, seq=999, type=CallEventType.ERROR
    ),
    # seq 0 already exists on B's call: must fail on the FK, not reveal that it exists.
    "call_event -> B's existing position": lambda a, b: CallEvent(
        tenant_id=a.tenant_id, call_id=b.call_id, seq=0, type=CallEventType.ERROR
    ),
    "change_request -> B's booking": lambda a, b: BookingChangeRequest(
        tenant_id=a.tenant_id,
        booking_id=b.booking_id,
        kind=ChangeRequestKind.CANCEL,
        requested_by=a.user_id,
    ),
    "message -> B's booking": lambda a, b: Message(
        tenant_id=a.tenant_id,
        booking_id=b.booking_id,
        kind=MessageKind.REMINDER,
        to_phone=random_e164(),
        body="A reminder.",
    ),
    "staff_service -> B's service": lambda a, b: StaffService(
        tenant_id=a.tenant_id, staff_id=a.staff_id, service_id=b.service_id
    ),
    "user -> B's staff": lambda a, b: User(
        tenant_id=a.tenant_id,
        email=f"{uuid.uuid4().hex}@example.com",
        password_hash="x",
        role=UserRole.STAFF,
        staff_id=b.staff_id,
    ),
}


@pytest.mark.parametrize("make_row", CROSS_REFERENCES.values(), ids=CROSS_REFERENCES.keys())
async def test_cannot_reference_another_tenants_rows(
    make_row: RowFactory, app_sessions: Sessions, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    action = adding(make_row(tenant_a, tenant_b))

    assert await failure_sqlstate(app_sessions, tenant_a.tenant_id, action) == (
        FOREIGN_KEY_VIOLATION
    )


# --- Missing tenant context fails closed -----------------------------------------


@pytest.mark.parametrize("table", ALL_TABLES)
async def test_without_tenant_context_nothing_is_visible(
    table: str, app_sessions: Sessions, tenant_a: SeededTenant
) -> None:
    async with app_sessions() as session, session.begin():
        assert await session.scalar(text(f"SELECT count(*) FROM {table}")) == 0


async def test_without_tenant_context_nothing_can_be_written(
    app_sessions: Sessions, tenant_a: SeededTenant
) -> None:
    action = adding(Staff(tenant_id=tenant_a.tenant_id, display_name="Orphan"))

    assert await failure_sqlstate(app_sessions, None, action) == INSUFFICIENT_PRIVILEGE


# --- The runtime role cannot turn isolation off ----------------------------------


@pytest.mark.parametrize(
    "statements",
    [
        ["ALTER TABLE bookings DISABLE ROW LEVEL SECURITY"],
        ["DROP POLICY tenant_isolation ON bookings"],
        ["TRUNCATE bookings"],
        ["SET LOCAL row_security = off", "SELECT count(*) FROM bookings"],
    ],
    ids=["disable-rls", "drop-policy", "truncate", "row-security-off"],
)
async def test_runtime_role_cannot_switch_rls_off(
    statements: list[str], app_sessions: Sessions, tenant_a: SeededTenant
) -> None:
    async def run(session: AsyncSession) -> None:
        for statement in statements:
            await session.execute(text(statement))

    assert await failure_sqlstate(app_sessions, tenant_a.tenant_id, run) == (INSUFFICIENT_PRIVILEGE)


async def test_runtime_role_cannot_see_migration_state(
    app_sessions: Sessions, owner_engine: AsyncEngine, tenant_a: SeededTenant
) -> None:
    async with owner_engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM alembic_version")) == 1
    async with tenant_transaction(app_sessions, tenant_a.tenant_id) as session:
        assert await session.scalar(text("SELECT count(*) FROM alembic_version")) == 0


# --- Catalog guards: fail when a future migration forgets isolation -------------


async def _names(owner_engine: AsyncEngine, sql: str) -> list[str]:
    async with owner_engine.connect() as conn:
        return list((await conn.execute(text(sql))).scalars().all())


async def test_every_table_has_rls_and_a_policy(owner_engine: AsyncEngine, migrated: None) -> None:
    missing = await _names(
        owner_engine,
        """
        SELECT c.relname FROM pg_class c
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'
          AND (NOT c.relrowsecurity
               OR (c.relname <> 'alembic_version'
                   AND NOT EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid)))
        """,
    )
    assert missing == []


async def test_every_table_has_non_null_tenant_id(
    owner_engine: AsyncEngine, migrated: None
) -> None:
    missing = await _names(
        owner_engine,
        """
        SELECT c.relname FROM pg_class c
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'
          AND c.relname NOT IN ('tenants', 'alembic_version')
          AND NOT EXISTS (
              SELECT 1 FROM pg_attribute a
              WHERE a.attrelid = c.oid AND a.attname = 'tenant_id' AND a.attnotnull)
        """,
    )
    assert missing == []


async def test_every_foreign_key_between_tenant_tables_includes_tenant_id(
    owner_engine: AsyncEngine, migrated: None
) -> None:
    tenant_blind = await _names(
        owner_engine,
        """
        SELECT con.conname FROM pg_constraint con
        WHERE con.contype = 'f'
          AND con.connamespace = 'public'::regnamespace
          AND con.confrelid <> 'tenants'::regclass
          AND NOT EXISTS (
              SELECT 1 FROM unnest(con.conkey) AS k(attnum)
              JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
              WHERE a.attname = 'tenant_id')
        """,
    )
    assert tenant_blind == []


async def test_every_unique_rule_includes_tenant_id(
    owner_engine: AsyncEngine, migrated: None
) -> None:
    """Otherwise a forged insert can learn from the error that another tenant's row exists.

    Allowed exceptions: single-column random or generated primary keys, and the two
    values that are unique across tenants on purpose.
    """
    leaky = await _names(
        owner_engine,
        """
        SELECT c.relname || ': ' || i.relname
        FROM pg_index x
        JOIN pg_class i ON i.oid = x.indexrelid
        JOIN pg_class c ON c.oid = x.indrelid
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'
          AND x.indisunique
          AND c.relname NOT IN ('tenants', 'alembic_version')
          AND NOT (x.indisprimary AND x.indnatts = 1)
          AND i.relname NOT IN ('uq_users_email', 'uq_phone_numbers_e164')
          AND NOT EXISTS (
              SELECT 1 FROM unnest(x.indkey) AS k(attnum)
              JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum
              WHERE a.attname = 'tenant_id')
        """,
    )
    assert leaky == []
