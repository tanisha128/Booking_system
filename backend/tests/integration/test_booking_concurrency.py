"""Requirement 1: a staff member can never be double-booked, even under concurrency.

Each attempt runs in its own transaction on its own pooled connection. A barrier
releases all INSERTs at the same moment, so Postgres (not test timing) decides
the winner. These tests bypass the service layer on purpose: they prove the
constraint alone can never allow a double booking. "Exactly one wins" is proven
through the full stack in test_api_bookings.py, where the calendar lock applies.
"""

import asyncio
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import DBAPIError, IntegrityError

from receptionist.core.db import (
    DEADLOCK_DETECTED,
    EXCLUSION_VIOLATION,
    QUERY_CANCELED,
    sqlstate,
    tenant_transaction,
)
from receptionist.modules.scheduling.models import Booking, BookingSource, BookingStatus, SlotHold
from tests.integration.factories import (
    BASE_TIME,
    SeededTenant,
    Sessions,
    add_staff,
    seed_tenant,
    slot,
)

ATTEMPTS = 20
OK = "ok"
# Without the application's calendar lock, losers may also be deadlock victims or time out.
REJECTED = {EXCLUSION_VIOLATION, DEADLOCK_DETECTED, QUERY_CANCELED}


def _assert_never_double_booked(results: list[str]) -> None:
    outcomes = Counter(results)
    assert outcomes[OK] <= 1, outcomes
    assert set(outcomes) - {OK} <= REJECTED, outcomes


@pytest.fixture(scope="module")
async def tenant(app_sessions: Sessions) -> SeededTenant:
    return await seed_tenant(app_sessions)


async def _book(
    sessions: Sessions,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    during: Range[datetime],
    barrier: asyncio.Barrier | None = None,
) -> str:
    """Try to book; return "ok" or the SQLSTATE that rejected it."""
    try:
        async with tenant_transaction(sessions, tenant.tenant_id) as session:
            session.add(
                Booking(
                    tenant_id=tenant.tenant_id,
                    staff_id=staff_id,
                    service_id=tenant.service_id,
                    customer_id=tenant.customer_id,
                    during=during,
                    source=BookingSource.AGENT,
                )
            )
            if barrier is not None:
                await barrier.wait()
            await session.flush()
    except DBAPIError as exc:
        return sqlstate(exc) or "unknown"
    return OK


async def _confirmed_count(sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID) -> int:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        count = await session.scalar(
            select(func.count())
            .select_from(Booking)
            .where(Booking.staff_id == staff_id, Booking.status == BookingStatus.CONFIRMED)
        )
    return count or 0


async def test_identical_slot_is_never_double_booked(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    [staff_id] = await add_staff(app_sessions, tenant)
    barrier = asyncio.Barrier(ATTEMPTS)

    results = await asyncio.gather(
        *(_book(app_sessions, tenant, staff_id, slot(BASE_TIME), barrier) for _ in range(ATTEMPTS))
    )

    _assert_never_double_booked(results)
    assert await _confirmed_count(app_sessions, tenant, staff_id) <= 1


async def test_partially_overlapping_slots_are_never_double_booked(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Start times 0..19 minutes apart, 30 minutes long: every pair overlaps."""
    [staff_id] = await add_staff(app_sessions, tenant)
    barrier = asyncio.Barrier(ATTEMPTS)

    results = await asyncio.gather(
        *(
            _book(app_sessions, tenant, staff_id, slot(BASE_TIME + timedelta(minutes=i)), barrier)
            for i in range(ATTEMPTS)
        )
    )

    _assert_never_double_booked(results)


async def test_back_to_back_slots_all_succeed(app_sessions: Sessions, tenant: SeededTenant) -> None:
    """[09:00, 09:30) and [09:30, 10:00) touch but do not overlap."""
    [staff_id] = await add_staff(app_sessions, tenant)
    barrier = asyncio.Barrier(ATTEMPTS)

    results = await asyncio.gather(
        *(
            _book(
                app_sessions, tenant, staff_id, slot(BASE_TIME + timedelta(minutes=30 * i)), barrier
            )
            for i in range(ATTEMPTS)
        )
    )

    assert results == [OK] * ATTEMPTS
    assert await _confirmed_count(app_sessions, tenant, staff_id) == ATTEMPTS


async def test_same_slot_for_different_staff_all_succeed(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    staff_ids = await add_staff(app_sessions, tenant, count=ATTEMPTS)
    barrier = asyncio.Barrier(ATTEMPTS)

    results = await asyncio.gather(
        *(_book(app_sessions, tenant, staff_id, slot(BASE_TIME), barrier) for staff_id in staff_ids)
    )

    assert results == [OK] * ATTEMPTS


async def test_cancelled_booking_frees_the_slot(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    [staff_id] = await add_staff(app_sessions, tenant)
    assert await _book(app_sessions, tenant, staff_id, slot(BASE_TIME)) == OK
    assert await _book(app_sessions, tenant, staff_id, slot(BASE_TIME)) == EXCLUSION_VIOLATION

    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        await session.execute(
            update(Booking)
            .where(Booking.staff_id == staff_id)
            .values(status=BookingStatus.CANCELLED, cancelled_at=datetime.now(UTC))
        )

    assert await _book(app_sessions, tenant, staff_id, slot(BASE_TIME)) == OK


async def test_reschedule_into_taken_slot_is_rejected(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    [staff_id] = await add_staff(app_sessions, tenant)
    later = BASE_TIME + timedelta(hours=2)
    assert await _book(app_sessions, tenant, staff_id, slot(BASE_TIME)) == OK
    assert await _book(app_sessions, tenant, staff_id, slot(later)) == OK

    with pytest.raises(IntegrityError) as caught:
        async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
            await session.execute(
                update(Booking)
                .where(Booking.staff_id == staff_id, Booking.during == slot(later))
                .values(during=slot(BASE_TIME + timedelta(minutes=15)))
            )

    assert sqlstate(caught.value) == EXCLUSION_VIOLATION


async def _hold(
    sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID, barrier: asyncio.Barrier
) -> str:
    try:
        async with tenant_transaction(sessions, tenant.tenant_id) as session:
            session.add(
                SlotHold(
                    tenant_id=tenant.tenant_id,
                    staff_id=staff_id,
                    service_id=tenant.service_id,
                    call_id=tenant.call_id,
                    during=slot(BASE_TIME),
                    expires_at=datetime.now(UTC) + timedelta(minutes=2),
                )
            )
            await barrier.wait()
            await session.flush()
    except DBAPIError as exc:
        return sqlstate(exc) or "unknown"
    return OK


async def test_concurrent_holds_on_one_slot_never_both_succeed(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    [staff_id] = await add_staff(app_sessions, tenant)
    barrier = asyncio.Barrier(ATTEMPTS)

    results = await asyncio.gather(
        *(_hold(app_sessions, tenant, staff_id, barrier) for _ in range(ATTEMPTS))
    )

    _assert_never_double_booked(results)
