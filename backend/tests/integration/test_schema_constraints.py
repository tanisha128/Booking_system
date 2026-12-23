"""Data rules the database enforces on its own, whatever the application does."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from receptionist.core.db import CHECK_VIOLATION, UNIQUE_VIOLATION, sqlstate, tenant_transaction
from receptionist.modules.catalog.models import Service
from receptionist.modules.customers.models import Customer
from receptionist.modules.scheduling.models import Booking, BookingSource, BookingStatus
from receptionist.modules.tenancy.models import User, UserRole
from tests.integration.factories import (
    BASE_TIME,
    SeededTenant,
    Sessions,
    adding,
    failure_sqlstate,
    seed_tenant,
    slot,
)

RESTRICT_VIOLATION = "23001"
NOT_NULL_VIOLATION = "23502"
END = BASE_TIME + timedelta(minutes=30)

RowFactory = Callable[[SeededTenant], Any]


@pytest.fixture(scope="module")
async def tenant(app_sessions: Sessions) -> SeededTenant:
    return await seed_tenant(app_sessions)


async def _customer_phone(sessions: Sessions, tenant: SeededTenant) -> str:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        phone = await session.scalar(
            text("SELECT phone_e164 FROM customers WHERE id = :id"), {"id": tenant.customer_id}
        )
    assert isinstance(phone, str)
    return phone


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE call_events SET payload = '{}'::jsonb WHERE call_id = :call_id",
        "DELETE FROM call_events WHERE call_id = :call_id",
    ],
    ids=["update", "delete"],
)
async def test_call_events_are_append_only(
    statement: str, app_sessions: Sessions, tenant: SeededTenant
) -> None:
    async def run(session: AsyncSession) -> None:
        await session.execute(text(statement), {"call_id": tenant.call_id})

    assert await failure_sqlstate(app_sessions, tenant.tenant_id, run) == RESTRICT_VIOLATION


async def test_call_events_cannot_be_truncated_even_by_owner(owner_engine: AsyncEngine) -> None:
    async with owner_engine.connect() as conn:
        with pytest.raises(DBAPIError) as caught:
            await conn.execute(text("TRUNCATE call_events"))
        await conn.rollback()

    assert sqlstate(caught.value) == RESTRICT_VIOLATION


def _booking(during: Range[datetime], **overrides: Any) -> RowFactory:
    def make(t: SeededTenant) -> Booking:
        values: dict[str, Any] = {
            "tenant_id": t.tenant_id,
            "staff_id": t.staff_id,
            "service_id": t.service_id,
            "customer_id": t.customer_id,
            "during": during,
            "source": BookingSource.DASHBOARD,
            **overrides,
        }
        return Booking(**values)

    return make


INVALID_ROWS: dict[str, RowFactory] = {
    "closed-range": _booking(Range(BASE_TIME, END, bounds="[]")),
    "open-range": _booking(Range(BASE_TIME, END, bounds="()")),
    "unbounded-range": _booking(Range(BASE_TIME, None, bounds="[)")),
    "longer-than-12-hours": _booking(slot(BASE_TIME, minutes=12 * 60 + 1)),
    "cancelled-without-timestamp": _booking(slot(BASE_TIME), status=BookingStatus.CANCELLED),
    "confirmed-with-cancel-timestamp": _booking(slot(BASE_TIME), cancelled_at=datetime.now(UTC)),
    "phone-not-e164": lambda t: Customer(tenant_id=t.tenant_id, phone_e164="555-1234"),
    "zero-duration-service": lambda t: Service(
        tenant_id=t.tenant_id, name="Zero", duration_minutes=0
    ),
    "mixed-case-email": lambda t: User(
        tenant_id=t.tenant_id,
        email=f"{uuid.uuid4().hex}@Example.com",
        password_hash="x",
        role=UserRole.OWNER,
    ),
    "staff-user-without-staff": lambda t: User(
        tenant_id=t.tenant_id,
        email=f"{uuid.uuid4().hex}@example.com",
        password_hash="x",
        role=UserRole.STAFF,
    ),
}


@pytest.mark.parametrize("make_row", INVALID_ROWS.values(), ids=INVALID_ROWS.keys())
async def test_check_constraints(
    make_row: RowFactory, app_sessions: Sessions, tenant: SeededTenant
) -> None:
    action = adding(make_row(tenant))

    assert await failure_sqlstate(app_sessions, tenant.tenant_id, action) == CHECK_VIOLATION


async def test_empty_range_is_rejected(app_sessions: Sessions, tenant: SeededTenant) -> None:
    """An empty range has no start, so the generated starts_at (NOT NULL) rejects it."""
    action = adding(_booking(Range(BASE_TIME, BASE_TIME, bounds="[)"))(tenant))

    assert await failure_sqlstate(app_sessions, tenant.tenant_id, action) == NOT_NULL_VIOLATION


async def test_starts_at_is_derived_from_during(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        row = (
            await session.execute(
                text("SELECT starts_at, lower(during) FROM bookings WHERE id = :id"),
                {"id": tenant.booking_id},
            )
        ).one()

    assert row[0] == row[1]


async def test_customer_phone_is_unique_within_a_tenant(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = await _customer_phone(app_sessions, tenant)
    action = adding(Customer(tenant_id=tenant.tenant_id, phone_e164=phone))

    assert await failure_sqlstate(app_sessions, tenant.tenant_id, action) == UNIQUE_VIOLATION


async def test_same_customer_phone_is_allowed_in_another_tenant(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    other = await seed_tenant(app_sessions)
    phone = await _customer_phone(app_sessions, tenant)
    action = adding(Customer(tenant_id=other.tenant_id, phone_e164=phone))

    assert await failure_sqlstate(app_sessions, other.tenant_id, action) is None
