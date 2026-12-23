"""Slot holds through the service layer the agent's tools will call, and the expiry job."""

import asyncio
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

import httpx2
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from receptionist.core.config import Settings
from receptionist.core.db import tenant_transaction
from receptionist.core.errors import AppError
from receptionist.jobs.expire_holds import expire_holds
from receptionist.modules.calls.models import CallChannel
from receptionist.modules.calls.service import CallService
from receptionist.modules.customers.schemas import CustomerInput
from receptionist.modules.scheduling.models import Booking, BookingSource, SlotHold
from receptionist.modules.scheduling.schemas import BookingCreate, BookingRead, SlotHoldRead
from receptionist.modules.scheduling.service import SLOT_HOLD_TTL, SchedulingService
from tests.integration.api_helpers import auth, booking_body, next_monday_at
from tests.integration.factories import (
    SeededTenant,
    Sessions,
    add_bookable_staff,
    random_e164,
    seed_tenant,
)

TEN_AM = next_monday_at(10)
CALLER = CustomerInput(phone="+15550107777", name="Asha")
OK = "ok"


@pytest.fixture(scope="module")
async def tenant(app_sessions: Sessions) -> SeededTenant:
    return await seed_tenant(app_sessions)


@pytest.fixture
async def staff_id(app_sessions: Sessions, tenant: SeededTenant) -> uuid.UUID:
    return await add_bookable_staff(app_sessions, tenant)


async def _new_call(sessions: Sessions, tenant: SeededTenant) -> uuid.UUID:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        call = await CallService(session, tenant.tenant_id).start_call(channel=CallChannel.WEBRTC)
    return call.id


async def _hold(
    sessions: Sessions,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    call_id: uuid.UUID,
    start: datetime = TEN_AM,
) -> SlotHoldRead:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        return await SchedulingService(session, tenant.tenant_id).hold_slot(
            staff_id=staff_id, service_id=tenant.service_id, start=start, call_id=call_id
        )


async def _confirm(
    sessions: Sessions,
    tenant: SeededTenant,
    hold_id: uuid.UUID,
    call_id: uuid.UUID,
    key: str | None = None,
) -> BookingRead:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        return await SchedulingService(session, tenant.tenant_id).confirm_hold(
            hold_id, call_id=call_id, customer=CALLER, idempotency_key=key
        )


async def _code_of(action: Awaitable[Any]) -> str:
    """ "ok" if it succeeded, otherwise its machine-readable error code."""
    try:
        await action
    except AppError as exc:
        return exc.code
    return OK


async def _holds_for(sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID) -> int:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        count = await session.scalar(
            select(func.count()).select_from(SlotHold).where(SlotHold.staff_id == staff_id)
        )
    return count or 0


async def _bookings_for(sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID) -> int:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        count = await session.scalar(
            select(func.count()).select_from(Booking).where(Booking.staff_id == staff_id)
        )
    return count or 0


async def _expire(engine: AsyncEngine, staff_id: uuid.UUID) -> None:
    """Age a hold past its expiry, as the owner, without waiting two minutes."""
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE slot_holds SET created_at = now() - interval '1 hour', "
                "expires_at = now() - interval '1 minute' WHERE staff_id = :s"
            ),
            {"s": staff_id},
        )


# --- Hold, then confirm -------------------------------------------------------------


async def test_a_hold_lasts_two_minutes(
    app_sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    call_id = await _new_call(app_sessions, tenant)

    hold = await _hold(app_sessions, tenant, staff_id, call_id)

    assert timedelta(minutes=2) == SLOT_HOLD_TTL
    assert hold.start == TEN_AM
    assert hold.end == TEN_AM + timedelta(minutes=30)
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        remaining: Any = await session.scalar(
            select(SlotHold.expires_at - func.now()).where(SlotHold.id == hold.id)
        )
    assert timedelta(seconds=100) < remaining <= SLOT_HOLD_TTL


async def test_confirming_turns_the_hold_into_a_booking(
    app_sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    call_id = await _new_call(app_sessions, tenant)
    hold = await _hold(app_sessions, tenant, staff_id, call_id)

    booking = await _confirm(app_sessions, tenant, hold.id, call_id)

    assert booking.start == TEN_AM
    assert booking.source is BookingSource.AGENT
    assert booking.call_id == call_id
    assert await _holds_for(app_sessions, tenant, staff_id) == 0


async def test_a_hold_blocks_other_callers_and_the_dashboard(
    api: httpx2.AsyncClient,
    integration_settings: Settings,
    app_sessions: Sessions,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
) -> None:
    first, second = await _new_call(app_sessions, tenant), await _new_call(app_sessions, tenant)
    await _hold(app_sessions, tenant, staff_id, first)

    other_caller = await _code_of(_hold(app_sessions, tenant, staff_id, second))
    dashboard = await api.post(
        "/api/v1/bookings",
        json=booking_body(tenant, staff_id, TEN_AM),
        headers=auth(integration_settings, tenant),
    )

    assert other_caller == "slot_taken"
    assert dashboard.json()["error"]["code"] == "slot_taken"


async def test_holding_again_renews_instead_of_conflicting(
    app_sessions: Sessions,
    owner_engine: AsyncEngine,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
) -> None:
    """A retried tool call, or the caller changing their mind to an overlapping time."""
    call_id = await _new_call(app_sessions, tenant)
    await _hold(app_sessions, tenant, staff_id, call_id)
    await _hold(app_sessions, tenant, staff_id, call_id)
    moved = await _hold(app_sessions, tenant, staff_id, call_id, TEN_AM + timedelta(minutes=15))

    assert await _holds_for(app_sessions, tenant, staff_id) == 1
    assert moved.start == TEN_AM + timedelta(minutes=15)


@pytest.mark.parametrize(
    ("start", "code"),
    [
        (next_monday_at(20), "outside_hours"),
        (next_monday_at(10) - timedelta(days=365), "in_the_past"),
    ],
    ids=["outside-hours", "in-the-past"],
)
async def test_a_time_that_cannot_be_booked_cannot_be_held(
    start: datetime,
    code: str,
    app_sessions: Sessions,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
) -> None:
    call_id = await _new_call(app_sessions, tenant)

    assert await _code_of(_hold(app_sessions, tenant, staff_id, call_id, start)) == code


async def test_a_booked_time_cannot_be_held(
    app_sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    first = await _new_call(app_sessions, tenant)
    hold = await _hold(app_sessions, tenant, staff_id, first)
    await _confirm(app_sessions, tenant, hold.id, first)
    second = await _new_call(app_sessions, tenant)

    assert await _code_of(_hold(app_sessions, tenant, staff_id, second)) == "slot_taken"


# --- Expiry and failure -------------------------------------------------------------


async def test_a_move_can_overlap_only_the_booking_being_moved(
    app_sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    async def book(start: datetime) -> BookingRead:
        async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
            return await SchedulingService(session, tenant.tenant_id).create_booking(
                BookingCreate(
                    staff_id=staff_id,
                    service_id=tenant.service_id,
                    start=start,
                    customer=CALLER,
                ),
                source=BookingSource.DASHBOARD,
            )

    async def hold_for_move(moving: BookingRead, start: datetime) -> SlotHoldRead:
        async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
            return await SchedulingService(session, tenant.tenant_id).hold_slot(
                staff_id=staff_id,
                service_id=tenant.service_id,
                start=start,
                call_id=await _new_call(app_sessions, tenant),
                moving_booking_id=moving.id,
            )

    moving = await book(TEN_AM)
    other = await book(TEN_AM + timedelta(hours=1))

    fifteen_later = TEN_AM + timedelta(minutes=15)
    assert (await hold_for_move(moving, fifteen_later)).start == fifteen_later
    with pytest.raises(AppError) as blocked:
        await hold_for_move(moving, other.start)
    assert blocked.value.code == "slot_taken"
    new_call = await _new_call(app_sessions, tenant)
    with pytest.raises(AppError) as not_moving:
        await _hold(app_sessions, tenant, staff_id, new_call, TEN_AM - timedelta(minutes=15))
    assert not_moving.value.code == "slot_taken"


async def test_an_expired_hold_cannot_be_confirmed_and_stops_blocking(
    app_sessions: Sessions,
    owner_engine: AsyncEngine,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
) -> None:
    first, second = await _new_call(app_sessions, tenant), await _new_call(app_sessions, tenant)
    hold = await _hold(app_sessions, tenant, staff_id, first)
    await _expire(owner_engine, staff_id)

    expired = await _code_of(_confirm(app_sessions, tenant, hold.id, first))
    retaken = await _hold(app_sessions, tenant, staff_id, second)

    assert expired == "hold_expired"
    assert retaken.call_id == second


async def test_another_calls_hold_cannot_be_confirmed(
    app_sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    owner, other = await _new_call(app_sessions, tenant), await _new_call(app_sessions, tenant)
    hold = await _hold(app_sessions, tenant, staff_id, owner)

    assert await _code_of(_confirm(app_sessions, tenant, hold.id, other)) == "hold_expired"
    assert await _holds_for(app_sessions, tenant, staff_id) == 1


async def test_if_confirming_fails_the_hold_survives(
    api: httpx2.AsyncClient,
    integration_settings: Settings,
    app_sessions: Sessions,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
) -> None:
    """Time off added after the hold: confirming is refused, and nothing is half-done."""
    call_id = await _new_call(app_sessions, tenant)
    hold = await _hold(app_sessions, tenant, staff_id, call_id)
    body = {
        "start": TEN_AM.isoformat(),
        "end": (TEN_AM + timedelta(hours=1)).isoformat(),
    }
    await api.post(
        f"/api/v1/hours/{staff_id}/time-off",
        json=body,
        headers=auth(integration_settings, tenant),
    )

    assert await _code_of(_confirm(app_sessions, tenant, hold.id, call_id)) == "outside_hours"
    assert await _holds_for(app_sessions, tenant, staff_id) == 1
    assert await _bookings_for(app_sessions, tenant, staff_id) == 0


async def test_released_hold_frees_the_time_and_releasing_twice_is_harmless(
    app_sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    call_id = await _new_call(app_sessions, tenant)
    hold = await _hold(app_sessions, tenant, staff_id, call_id)

    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        service = SchedulingService(session, tenant.tenant_id)
        first = await service.release_hold(hold.id, call_id=call_id)
        second = await service.release_hold(hold.id, call_id=call_id)

    assert (first, second) == (True, False)
    assert await _holds_for(app_sessions, tenant, staff_id) == 0


async def test_ending_a_call_releases_its_holds(
    app_sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    call_id = await _new_call(app_sessions, tenant)
    await _hold(app_sessions, tenant, staff_id, call_id)

    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        await CallService(session, tenant.tenant_id).end_call(call_id)

    assert await _holds_for(app_sessions, tenant, staff_id) == 0


# --- Concurrency --------------------------------------------------------------------


async def test_simultaneous_holds_exactly_one_wins(
    app_sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    calls = [await _new_call(app_sessions, tenant) for _ in range(20)]

    results = await asyncio.gather(
        *(_code_of(_hold(app_sessions, tenant, staff_id, call)) for call in calls)
    )

    assert Counter(results) == {OK: 1, "slot_taken": 19}


async def test_a_hold_and_a_booking_never_both_get_the_time(
    api: httpx2.AsyncClient,
    integration_settings: Settings,
    app_sessions: Sessions,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
) -> None:
    headers = auth(integration_settings, tenant)
    call_id = await _new_call(app_sessions, tenant)
    for round_number in range(8):
        start = TEN_AM + timedelta(hours=1, minutes=30 * round_number)
        hold, booking = await asyncio.gather(
            _code_of(_hold(app_sessions, tenant, staff_id, call_id, start)),
            api.post(
                "/api/v1/bookings",
                json=booking_body(tenant, staff_id, start, phone=random_e164()),
                headers=headers,
            ),
        )
        async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
            await SchedulingService(session, tenant.tenant_id).release_holds_for_call(call_id)
        assert (hold == OK) != (booking.status_code == 201), (hold, booking.text)


async def test_retried_confirm_with_a_key_returns_the_same_booking(
    app_sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    call_id = await _new_call(app_sessions, tenant)
    hold = await _hold(app_sessions, tenant, staff_id, call_id)
    key = uuid.uuid4().hex

    first = await _confirm(app_sessions, tenant, hold.id, call_id, key)
    retry = await _confirm(app_sessions, tenant, hold.id, call_id, key)

    assert first.id == retry.id
    assert await _bookings_for(app_sessions, tenant, staff_id) == 1


async def test_simultaneous_confirms_create_one_booking(
    app_sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    call_id = await _new_call(app_sessions, tenant)
    hold = await _hold(app_sessions, tenant, staff_id, call_id)

    results = await asyncio.gather(
        *(_code_of(_confirm(app_sessions, tenant, hold.id, call_id)) for _ in range(10))
    )

    assert Counter(results) == {OK: 1, "hold_expired": 9}
    assert await _bookings_for(app_sessions, tenant, staff_id) == 1


# --- Isolation ----------------------------------------------------------------------


async def test_another_tenant_cannot_confirm_or_release_a_hold(
    app_sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    call_id = await _new_call(app_sessions, tenant)
    hold = await _hold(app_sessions, tenant, staff_id, call_id)
    other = await seed_tenant(app_sessions)

    confirmed = await _code_of(_confirm(app_sessions, other, hold.id, call_id))
    async with tenant_transaction(app_sessions, other.tenant_id) as session:
        released = await SchedulingService(session, other.tenant_id).release_hold(
            hold.id, call_id=call_id
        )

    assert confirmed == "hold_expired"
    assert released is False
    assert await _holds_for(app_sessions, tenant, staff_id) == 1


# --- The expiry job -----------------------------------------------------------------


async def test_job_removes_expired_holds_from_every_tenant_and_nothing_else(
    app_sessions: Sessions,
    owner_engine: AsyncEngine,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
) -> None:
    other = await seed_tenant(app_sessions)
    other_staff = await add_bookable_staff(app_sessions, other)
    live_staff = await add_bookable_staff(app_sessions, tenant)
    await _hold(app_sessions, tenant, staff_id, await _new_call(app_sessions, tenant))
    await _hold(app_sessions, other, other_staff, await _new_call(app_sessions, other))
    await _hold(app_sessions, tenant, live_staff, await _new_call(app_sessions, tenant))
    await _expire(owner_engine, staff_id)
    await _expire(owner_engine, other_staff)

    removed = await expire_holds({"sessions": app_sessions})

    assert removed >= 2
    assert await _holds_for(app_sessions, tenant, staff_id) == 0
    assert await _holds_for(app_sessions, other, other_staff) == 0
    assert await _holds_for(app_sessions, tenant, live_staff) == 1


async def test_job_with_nothing_to_do_is_quiet(app_sessions: Sessions) -> None:
    run: Callable[[dict[str, Any]], Awaitable[int]] = expire_holds
    await run({"sessions": app_sessions})

    assert await run({"sessions": app_sessions}) == 0
