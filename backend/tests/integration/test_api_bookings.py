"""Booking rules through the full stack: HTTP, auth, service, repository, real Postgres."""

import asyncio
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx2
import pytest
from sqlalchemy import func, select

from receptionist.core.config import Settings
from receptionist.core.db import set_tenant_context, tenant_transaction
from receptionist.modules.customers.models import Customer
from receptionist.modules.scheduling.models import (
    Booking,
    BookingSource,
    BookingStatus,
    SlotHold,
    TimeOff,
)
from receptionist.modules.scheduling.repository import SchedulingRepository
from receptionist.modules.scheduling.schemas import BookingRead
from receptionist.modules.scheduling.service import SchedulingService
from tests.integration.api_helpers import Headers, auth, booking_body, next_monday_at
from tests.integration.factories import (
    SeededTenant,
    Sessions,
    add_bookable_staff,
    add_staff,
    random_e164,
    seed_tenant,
    slot,
)

BOOKINGS = "/api/v1/bookings"
ATTEMPTS = 20
TEN_AM = next_monday_at(10)


@pytest.fixture(scope="module")
async def tenant(app_sessions: Sessions) -> SeededTenant:
    return await seed_tenant(app_sessions)


@pytest.fixture
def headers(integration_settings: Settings, tenant: SeededTenant) -> Headers:
    return auth(integration_settings, tenant)


@pytest.fixture
async def staff_id(app_sessions: Sessions, tenant: SeededTenant) -> uuid.UUID:
    return await add_bookable_staff(app_sessions, tenant)


def _code(response: httpx2.Response) -> str:
    code: str = response.json()["error"]["code"]
    return code


async def _hold(
    sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID, start: datetime, seconds: float
) -> None:
    """A slot hold directly in the database, valid for `seconds`."""
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        session.add(
            SlotHold(
                tenant_id=tenant.tenant_id,
                staff_id=staff_id,
                service_id=tenant.service_id,
                call_id=tenant.call_id,
                during=slot(start),
                expires_at=datetime.now(UTC) + timedelta(seconds=seconds),
            )
        )


# --- Creating ---------------------------------------------------------------------


async def test_create_booking(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    response = await api.post(
        BOOKINGS, json=booking_body(tenant, staff_id, TEN_AM), headers=headers
    )

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "confirmed"
    assert body["source"] == "dashboard"
    assert datetime.fromisoformat(body["start"]) == TEN_AM
    assert datetime.fromisoformat(body["end"]) == TEN_AM + timedelta(minutes=30)


async def test_booking_is_saved(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    response = await api.post(
        BOOKINGS, json=booking_body(tenant, staff_id, TEN_AM), headers=headers
    )

    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        saved = await session.get(Booking, uuid.UUID(response.json()["id"]))
    assert saved is not None


async def test_times_are_accepted_in_any_offset_and_returned_in_utc(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    body = booking_body(tenant, staff_id, TEN_AM)
    body["start"] = TEN_AM.astimezone(ZoneInfo("Asia/Kolkata")).isoformat()

    response = await api.post(BOOKINGS, json=body, headers=headers)

    assert response.status_code == 201
    assert response.json()["start"].endswith("Z")
    assert datetime.fromisoformat(response.json()["start"]) == TEN_AM


async def test_time_without_an_offset_is_rejected(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    body = booking_body(tenant, staff_id, TEN_AM)
    body["start"] = "2030-01-07T10:00:00"

    response = await api.post(BOOKINGS, json=body, headers=headers)

    assert response.status_code == 422
    assert _code(response) == "validation_error"


async def test_repeat_customer_is_reused_and_keeps_their_name(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    phone = random_e164()
    first = booking_body(tenant, staff_id, TEN_AM, phone=phone)
    second = booking_body(tenant, staff_id, TEN_AM + timedelta(hours=1), phone=phone)
    second["customer"] = {"phone": phone}

    responses = [await api.post(BOOKINGS, json=b, headers=headers) for b in (first, second)]

    assert responses[0].json()["customer_id"] == responses[1].json()["customer_id"]
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        customer = await session.scalar(select(Customer).where(Customer.phone_e164 == phone))
    assert customer is not None
    assert customer.name == "Asha"


# --- Rules, and the machine-readable codes the agent will branch on -----------------


@pytest.mark.parametrize(
    ("start", "code"),
    [
        (next_monday_at(7), "outside_hours"),
        (next_monday_at(16, 45), "outside_hours"),  # would run past the end of the shift
        (next_monday_at(10) - timedelta(days=365), "in_the_past"),
    ],
    ids=["before-opening", "runs-past-closing", "in-the-past"],
)
async def test_booking_outside_allowed_times_is_rejected(
    start: datetime,
    code: str,
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
) -> None:
    response = await api.post(BOOKINGS, json=booking_body(tenant, staff_id, start), headers=headers)

    assert response.status_code == 422
    assert _code(response) == code


async def test_booking_during_time_off_is_rejected(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        session.add(TimeOff(tenant_id=tenant.tenant_id, staff_id=staff_id, during=slot(TEN_AM, 60)))

    response = await api.post(
        BOOKINGS, json=booking_body(tenant, staff_id, TEN_AM), headers=headers
    )

    assert _code(response) == "outside_hours"


async def test_booking_a_taken_slot_returns_slot_taken(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    body = booking_body(tenant, staff_id, TEN_AM)
    await api.post(BOOKINGS, json=body, headers=headers)

    response = await api.post(BOOKINGS, json=body, headers=headers)

    assert response.status_code == 409
    assert _code(response) == "slot_taken"


async def test_slot_held_by_another_caller_returns_slot_taken(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    await _hold(app_sessions, tenant, staff_id, TEN_AM, seconds=120)

    response = await api.post(
        BOOKINGS, json=booking_body(tenant, staff_id, TEN_AM), headers=headers
    )

    assert _code(response) == "slot_taken"


async def test_expired_hold_does_not_block_a_booking(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    await _hold(app_sessions, tenant, staff_id, TEN_AM, seconds=0.2)
    await asyncio.sleep(0.3)

    response = await api.post(
        BOOKINGS, json=booking_body(tenant, staff_id, TEN_AM), headers=headers
    )

    assert response.status_code == 201


async def test_staff_who_does_not_offer_the_service_is_rejected(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, app_sessions: Sessions
) -> None:
    [unrelated] = await add_staff(app_sessions, tenant)

    response = await api.post(
        BOOKINGS, json=booking_body(tenant, unrelated, TEN_AM), headers=headers
    )

    assert _code(response) == "service_not_offered"


async def test_failed_booking_leaves_no_customer_behind(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    """The transaction is all-or-nothing, even though the customer is written first."""
    await api.post(BOOKINGS, json=booking_body(tenant, staff_id, TEN_AM), headers=headers)
    phone = random_e164()

    response = await api.post(
        BOOKINGS, json=booking_body(tenant, staff_id, TEN_AM, phone=phone), headers=headers
    )

    assert _code(response) == "slot_taken"
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        count = await session.scalar(
            select(func.count()).select_from(Customer).where(Customer.phone_e164 == phone)
        )
    assert count == 0


# --- Requirement 1, through the whole stack -----------------------------------------


async def test_concurrent_requests_for_one_slot_exactly_one_wins(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    responses = await asyncio.gather(
        *(
            api.post(
                BOOKINGS,
                json=booking_body(tenant, staff_id, TEN_AM, phone=random_e164()),
                headers=headers,
            )
            for _ in range(ATTEMPTS)
        )
    )

    assert Counter(r.status_code for r in responses) == {201: 1, 409: ATTEMPTS - 1}
    losers = [r for r in responses if r.status_code == 409]
    assert {_code(r) for r in losers} == {"slot_taken"}


async def _hold_calendar_lock(sessions: Sessions, staff_id: uuid.UUID, tenant: SeededTenant) -> Any:
    session = sessions()
    await session.begin()
    await set_tenant_context(session, tenant.tenant_id)
    await SchedulingRepository(session, tenant.tenant_id).lock_staff_calendar(staff_id)
    return session


async def test_writers_for_one_staff_member_take_turns(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    holder = await _hold_calendar_lock(app_sessions, staff_id, tenant)
    request = asyncio.create_task(
        api.post(BOOKINGS, json=booking_body(tenant, staff_id, TEN_AM), headers=headers)
    )

    await asyncio.sleep(0.3)
    waited = not request.done()
    await holder.rollback()
    await holder.close()
    response = await request

    assert waited
    assert response.status_code == 201


async def test_other_staff_do_not_wait_in_that_queue(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    colleague = await add_bookable_staff(app_sessions, tenant)
    holder = await _hold_calendar_lock(app_sessions, staff_id, tenant)

    try:
        response = await asyncio.wait_for(
            api.post(BOOKINGS, json=booking_body(tenant, colleague, TEN_AM), headers=headers),
            timeout=1.5,
        )
    finally:
        await holder.rollback()
        await holder.close()

    assert response.status_code == 201


async def test_a_lock_wait_that_times_out_is_reported_as_busy(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    """The 2 second statement timeout expires in the queue: a clear, retryable error."""
    holder = await _hold_calendar_lock(app_sessions, staff_id, tenant)

    try:
        response = await api.post(
            BOOKINGS, json=booking_body(tenant, staff_id, TEN_AM), headers=headers
        )
    finally:
        await holder.rollback()
        await holder.close()

    assert response.status_code == 503
    assert _code(response) == "slot_busy"
    retried = await api.post(BOOKINGS, json=booking_body(tenant, staff_id, TEN_AM), headers=headers)
    assert retried.status_code == 201


# --- Idempotency: tool calls and webhooks get retried --------------------------------


async def test_retry_with_the_same_key_returns_the_original_booking(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    keyed = {**headers, "Idempotency-Key": uuid.uuid4().hex}
    body = booking_body(tenant, staff_id, TEN_AM)

    first = await api.post(BOOKINGS, json=body, headers=keyed)
    retry = await api.post(BOOKINGS, json=body, headers=keyed)

    assert first.status_code == retry.status_code == 201
    assert first.json() == retry.json()


async def test_concurrent_retries_create_one_booking(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    keyed = {**headers, "Idempotency-Key": uuid.uuid4().hex}
    body = booking_body(tenant, staff_id, TEN_AM)

    responses = await asyncio.gather(
        *(api.post(BOOKINGS, json=body, headers=keyed) for _ in range(ATTEMPTS))
    )

    assert {r.status_code for r in responses} == {201}
    assert len({r.json()["id"] for r in responses}) == 1
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        count = await session.scalar(
            select(func.count()).select_from(Booking).where(Booking.staff_id == staff_id)
        )
    assert count == 1


async def test_same_key_with_a_different_request_is_rejected(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    keyed = {**headers, "Idempotency-Key": uuid.uuid4().hex}
    await api.post(BOOKINGS, json=booking_body(tenant, staff_id, TEN_AM), headers=keyed)

    response = await api.post(
        BOOKINGS, json=booking_body(tenant, staff_id, TEN_AM + timedelta(hours=1)), headers=keyed
    )

    assert response.status_code == 409
    assert _code(response) == "idempotency_key_reused"


async def test_a_failed_attempt_does_not_burn_its_key(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    """slot_taken rolls the claim back, so the same key can succeed once the slot frees up."""
    body = booking_body(tenant, staff_id, TEN_AM)
    blocker = await api.post(BOOKINGS, json=body, headers=headers)
    keyed = {**headers, "Idempotency-Key": uuid.uuid4().hex}

    rejected = await api.post(BOOKINGS, json=body, headers=keyed)
    await api.post(f"{BOOKINGS}/{blocker.json()['id']}/cancel", headers=headers)
    retried = await api.post(BOOKINGS, json=body, headers=keyed)

    assert _code(rejected) == "slot_taken"
    assert retried.status_code == 201


async def test_the_same_key_in_another_tenant_is_independent(
    api: httpx2.AsyncClient,
    integration_settings: Settings,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    other = await seed_tenant(app_sessions)
    other_staff = await add_bookable_staff(app_sessions, other)
    key = uuid.uuid4().hex

    first = await api.post(
        BOOKINGS,
        json=booking_body(tenant, staff_id, TEN_AM),
        headers={**headers, "Idempotency-Key": key},
    )
    second = await api.post(
        BOOKINGS,
        json=booking_body(other, other_staff, TEN_AM),
        headers={**auth(integration_settings, other), "Idempotency-Key": key},
    )

    assert first.status_code == second.status_code == 201
    assert first.json()["id"] != second.json()["id"]


# --- Rescheduling and cancelling ----------------------------------------------------


async def _book(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    start: datetime = TEN_AM,
) -> str:
    response = await api.post(BOOKINGS, json=booking_body(tenant, staff_id, start), headers=headers)
    assert response.status_code == 201, response.text
    booking_id: str = response.json()["id"]
    return booking_id


async def test_reschedule_moves_the_booking_and_frees_the_old_slot(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    booking_id = await _book(api, headers, tenant, staff_id)
    later = TEN_AM + timedelta(hours=2)

    moved = await api.post(
        f"{BOOKINGS}/{booking_id}/reschedule", json={"start": later.isoformat()}, headers=headers
    )

    assert moved.status_code == 200
    assert moved.json()["id"] == booking_id
    assert datetime.fromisoformat(moved.json()["start"]) == later
    assert datetime.fromisoformat(moved.json()["end"]) == later + timedelta(minutes=30)
    await _book(api, headers, tenant, staff_id, TEN_AM)  # the old slot is open again


async def test_reschedule_into_a_taken_slot_changes_nothing(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    await _book(api, headers, tenant, staff_id)
    later = TEN_AM + timedelta(hours=2)
    booking_id = await _book(api, headers, tenant, staff_id, later)

    response = await api.post(
        f"{BOOKINGS}/{booking_id}/reschedule",
        json={"start": TEN_AM.isoformat()},
        headers=headers,
    )

    assert _code(response) == "slot_taken"
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        saved = await session.get(Booking, uuid.UUID(booking_id))
    assert saved is not None
    assert saved.starts_at == later


async def test_reschedule_outside_hours_is_rejected(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    booking_id = await _book(api, headers, tenant, staff_id)

    response = await api.post(
        f"{BOOKINGS}/{booking_id}/reschedule",
        json={"start": next_monday_at(20).isoformat()},
        headers=headers,
    )

    assert _code(response) == "outside_hours"


async def test_reschedule_can_move_to_another_staff_member(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    booking_id = await _book(api, headers, tenant, staff_id)
    colleague = await add_bookable_staff(app_sessions, tenant)

    moved = await api.post(
        f"{BOOKINGS}/{booking_id}/reschedule",
        json={"start": TEN_AM.isoformat(), "staff_id": str(colleague)},
        headers=headers,
    )

    assert moved.status_code == 200
    assert moved.json()["staff_id"] == str(colleague)


async def test_cancelled_booking_cannot_be_rescheduled(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    booking_id = await _book(api, headers, tenant, staff_id)
    await api.post(f"{BOOKINGS}/{booking_id}/cancel", headers=headers)

    response = await api.post(
        f"{BOOKINGS}/{booking_id}/reschedule",
        json={"start": TEN_AM.isoformat()},
        headers=headers,
    )

    assert response.status_code == 409
    assert _code(response) == "booking_not_active"


async def test_cancel_frees_the_slot_and_is_safe_to_repeat(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    booking_id = await _book(api, headers, tenant, staff_id)

    first = await api.post(f"{BOOKINGS}/{booking_id}/cancel", headers=headers)
    second = await api.post(f"{BOOKINGS}/{booking_id}/cancel", headers=headers)

    assert first.status_code == second.status_code == 200
    assert first.json()["status"] == "cancelled"
    assert first.json()["cancelled_at"] == second.json()["cancelled_at"]
    await _book(api, headers, tenant, staff_id)


async def test_concurrent_reschedules_to_one_slot_exactly_one_wins(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    target = TEN_AM.isoformat()
    ids = [
        await _book(api, headers, tenant, staff_id, TEN_AM + timedelta(minutes=30 * (i + 1)))
        for i in range(10)
    ]

    responses = await asyncio.gather(
        *(
            api.post(f"{BOOKINGS}/{b}/reschedule", json={"start": target}, headers=headers)
            for b in ids
        )
    )

    assert Counter(r.status_code for r in responses) == {200: 1, 409: 9}


# --- Listing ------------------------------------------------------------------------


async def test_list_returns_overlapping_bookings_in_order(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    later = await _book(api, headers, tenant, staff_id, TEN_AM + timedelta(hours=1))
    earlier = await _book(api, headers, tenant, staff_id, TEN_AM)
    await _book(api, headers, tenant, staff_id, TEN_AM + timedelta(hours=5))

    response = await api.get(
        BOOKINGS,
        params={
            "start": (TEN_AM + timedelta(minutes=15)).isoformat(),  # inside the first booking
            "end": (TEN_AM + timedelta(hours=2)).isoformat(),
            "staff_id": str(staff_id),
        },
        headers=headers,
    )

    assert [b["id"] for b in response.json()] == [earlier, later]


async def test_list_filters_by_status(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    cancelled = await _book(api, headers, tenant, staff_id)
    await api.post(f"{BOOKINGS}/{cancelled}/cancel", headers=headers)
    await _book(api, headers, tenant, staff_id)

    response = await api.get(
        BOOKINGS,
        params={
            "start": TEN_AM.isoformat(),
            "end": (TEN_AM + timedelta(hours=1)).isoformat(),
            "staff_id": str(staff_id),
            "status": "cancelled",
        },
        headers=headers,
    )

    assert [b["id"] for b in response.json()] == [cancelled]


async def test_list_says_who_each_booking_is_for(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    """The dashboard shows names, not customer ids. A caller may never have given one."""
    named_phone, unnamed_phone = random_e164(), random_e164()
    named = booking_body(tenant, staff_id, TEN_AM, phone=named_phone)
    unnamed = booking_body(tenant, staff_id, TEN_AM + timedelta(hours=1), phone=unnamed_phone)
    unnamed["customer"] = {"phone": unnamed_phone}
    for body in (named, unnamed):
        created = await api.post(BOOKINGS, json=body, headers=headers)
        assert created.status_code == 201, created.text

    response = await api.get(
        BOOKINGS,
        params={
            "start": TEN_AM.isoformat(),
            "end": (TEN_AM + timedelta(hours=2)).isoformat(),
            "staff_id": str(staff_id),
        },
        headers=headers,
    )

    assert response.status_code == 200, response.text
    assert [
        (b["customer_name"], b["customer_phone"], b["previous_visits"]) for b in response.json()
    ] == [("Asha", named_phone, 0), (None, unnamed_phone, 0)]


async def test_two_people_on_one_phone_keep_their_own_names(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    """The newest name used to replace the older one on every booking from that number."""
    phone = random_e164()
    for hour, name in enumerate(("Asha", "Ravi", None)):
        body = booking_body(tenant, staff_id, TEN_AM + timedelta(hours=hour), phone=phone)
        body["customer"] = {"phone": phone, **({"name": name} if name else {})}
        created = await api.post(BOOKINGS, json=body, headers=headers)
        assert created.status_code == 201, created.text
    first = await api.get(
        BOOKINGS,
        params={
            "start": TEN_AM.isoformat(),
            "end": (TEN_AM + timedelta(hours=3)).isoformat(),
            "staff_id": str(staff_id),
        },
        headers=headers,
    )

    assert [b["customer_name"] for b in first.json()] == ["Asha", "Ravi", "Ravi"]


async def test_moving_a_booking_keeps_its_name(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    phone = random_e164()
    asha = booking_body(tenant, staff_id, TEN_AM, phone=phone)
    ravi = booking_body(tenant, staff_id, TEN_AM + timedelta(hours=1), phone=phone)
    ravi["customer"] = {"phone": phone, "name": "Ravi"}
    booked = await api.post(BOOKINGS, json=asha, headers=headers)
    await api.post(BOOKINGS, json=ravi, headers=headers)

    moved = await api.post(
        f"{BOOKINGS}/{booked.json()['id']}/reschedule",
        json={"start": (TEN_AM + timedelta(hours=3)).isoformat()},
        headers=headers,
    )

    assert moved.status_code == 200, moved.text
    assert moved.json()["customer_name"] == "Asha"


async def test_each_listed_booking_says_how_often_the_customer_had_been_in_before(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Only appointments that had already happened count: not cancelled ones, not future ones."""
    first_visit = datetime(2031, 3, 3, 9, tzinfo=UTC)
    now = first_visit + timedelta(days=2)
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        customer = Customer(tenant_id=tenant.tenant_id, phone_e164=random_e164(), name="Ravi")
        session.add(customer)
        await session.flush()

        def booked(start: datetime, *, cancelled: bool = False) -> Booking:
            return Booking(
                tenant_id=tenant.tenant_id,
                staff_id=tenant.staff_id,
                service_id=tenant.service_id,
                customer_id=customer.id,
                during=slot(start),
                source=BookingSource.DASHBOARD,
                status=BookingStatus.CANCELLED if cancelled else BookingStatus.CONFIRMED,
                cancelled_at=start if cancelled else None,
            )

        visited = booked(first_visit)
        cancelled = booked(first_visit + timedelta(days=1), cancelled=True)
        next_week = booked(first_visit + timedelta(days=7))
        week_after = booked(first_visit + timedelta(days=14))
        session.add_all([visited, cancelled, next_week, week_after])
        await session.flush()

        scheduling = SchedulingService(session, tenant.tenant_id, now=lambda: now)
        listed = await scheduling.with_customers(
            [BookingRead.from_model(b) for b in (visited, cancelled, next_week, week_after)]
        )
        visits_so_far = await scheduling.past_visits(customer.id)
        stranger = Customer(tenant_id=tenant.tenant_id, phone_e164=random_e164())
        session.add(stranger)
        await session.flush()
        strangers_visits = await scheduling.past_visits(stranger.id)

    assert [item.previous_visits for item in listed] == [0, 1, 1, 1]
    assert visits_so_far == 1
    assert strangers_visits == 0


@pytest.mark.parametrize(
    "span", [timedelta(hours=-1), timedelta(days=63)], ids=["backwards", "too-long"]
)
async def test_list_rejects_bad_windows(
    span: timedelta, api: httpx2.AsyncClient, headers: Headers
) -> None:
    response = await api.get(
        BOOKINGS,
        params={"start": TEN_AM.isoformat(), "end": (TEN_AM + span).isoformat()},
        headers=headers,
    )

    assert response.status_code == 422
    assert _code(response) == "invalid_request"
