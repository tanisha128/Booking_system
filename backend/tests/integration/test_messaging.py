"""Texts to patients, end to end on real Postgres: queued with the booking, sent by the worker."""

import uuid
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from sqlalchemy import func, select, text, update

from receptionist.core.config import Settings
from receptionist.core.db import tenant_transaction
from receptionist.core.security import Role
from receptionist.integrations.messaging.base import (
    DeliveryState,
    OutboxOnly,
    SmsRejectedError,
    SmsRetryableError,
)
from receptionist.integrations.messaging.fake import FakeSmsSender
from receptionist.jobs.messages import queue_reminders, send_messages
from receptionist.modules.customers.schemas import CustomerInput
from receptionist.modules.customers.service import CustomerService
from receptionist.modules.messaging.models import Message, MessageKind, MessageStatus
from receptionist.modules.messaging.service import RETRY_DELAYS, MessagingService
from receptionist.modules.scheduling.models import Booking, BookingSource
from receptionist.modules.scheduling.service import SchedulingService
from tests.integration.api_helpers import Headers, auth, booking_body, next_monday_at
from tests.integration.factories import (
    SeededTenant,
    Sessions,
    add_bookable_staff,
    random_e164,
    seed_tenant,
    slot,
)

BOOKINGS = "/api/v1/bookings"
MESSAGES = "/api/v1/messages"
TEN_AM = next_monday_at(10)


@pytest.fixture(scope="module")
async def tenant(app_sessions: Sessions) -> SeededTenant:
    """A clinic whose seeded text has already gone out, so each test sees only its own."""
    seeded = await seed_tenant(app_sessions)
    async with tenant_transaction(app_sessions, seeded.tenant_id) as session:
        await session.execute(update(Message).values(status=MessageStatus.DELIVERED))
    return seeded


@pytest.fixture
def headers(integration_settings: Settings, tenant: SeededTenant) -> Headers:
    return auth(integration_settings, tenant)


@pytest.fixture
async def staff_id(app_sessions: Sessions, tenant: SeededTenant) -> uuid.UUID:
    return await add_bookable_staff(app_sessions, tenant)


async def _texts(sessions: Sessions, tenant: SeededTenant, phone: str) -> list[Message]:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        rows = await session.scalars(
            select(Message).where(Message.to_phone == phone).order_by(Message.created_at)
        )
        return list(rows)


async def _book(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID, phone: str
) -> dict[str, object]:
    response = await api.post(
        BOOKINGS, json=booking_body(tenant, staff_id, TEN_AM, phone), headers=headers
    )
    assert response.status_code == 201, response.text
    booking: dict[str, object] = response.json()
    return booking


# --- Queued with the booking change ---------------------------------------------------


async def test_a_booking_queues_its_confirmation(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    phone = random_e164()
    booking = await _book(api, headers, tenant, staff_id, phone)

    [message] = await _texts(app_sessions, tenant, phone)
    assert message.kind is MessageKind.BOOKING_CONFIRMED
    assert message.status is MessageStatus.QUEUED
    assert str(message.booking_id) == booking["id"]
    assert message.appointment_at == TEN_AM
    assert message.recipient_name == "Asha"
    assert message.body.startswith("Hi Asha, your Consultation with Staff ")
    assert " is booked for Mon " in message.body


async def test_moving_and_cancelling_queue_their_texts_once(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    phone = random_e164()
    booking = await _book(api, headers, tenant, staff_id, phone)
    moved_to = TEN_AM + timedelta(hours=2)

    moved = await api.post(
        f"{BOOKINGS}/{booking['id']}/reschedule",
        json={"start": moved_to.isoformat()},
        headers=headers,
    )
    for _ in range(2):  # cancelling twice is harmless, and texts once
        cancelled = await api.post(f"{BOOKINGS}/{booking['id']}/cancel", headers=headers)
        assert cancelled.status_code == 200

    assert moved.status_code == 200
    texts = await _texts(app_sessions, tenant, phone)
    assert [text.kind for text in texts] == [
        MessageKind.BOOKING_CONFIRMED,
        MessageKind.BOOKING_MOVED,
        MessageKind.BOOKING_CANCELLED,
    ]
    assert "has moved to Mon" in texts[1].body
    assert texts[1].appointment_at == moved_to
    assert "has been cancelled" in texts[2].body


async def test_a_refused_booking_queues_nothing(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    await _book(api, headers, tenant, staff_id, random_e164())
    second_phone = random_e164()

    taken = await api.post(
        BOOKINGS, json=booking_body(tenant, staff_id, TEN_AM, second_phone), headers=headers
    )

    assert taken.status_code == 409
    assert await _texts(app_sessions, tenant, second_phone) == []


async def test_a_repeated_request_texts_once(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    phone = random_e164()
    body = booking_body(tenant, staff_id, TEN_AM, phone)
    keyed = {**headers, "Idempotency-Key": uuid.uuid4().hex}

    first = await api.post(BOOKINGS, json=body, headers=keyed)
    again = await api.post(BOOKINGS, json=body, headers=keyed)

    assert first.json()["id"] == again.json()["id"]
    assert len(await _texts(app_sessions, tenant, phone)) == 1


async def test_the_agents_booking_for_someone_else_names_both(
    app_sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    phone = random_e164()
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        scheduling = SchedulingService(session, tenant.tenant_id)
        hold = await scheduling.hold_slot(
            staff_id=staff_id, service_id=tenant.service_id, start=TEN_AM, call_id=tenant.call_id
        )
        await scheduling.confirm_hold(
            hold.id,
            call_id=tenant.call_id,
            customer=CustomerInput(phone=phone, name="Priya"),
            booked_for="Seema",
        )

    [message] = await _texts(app_sessions, tenant, phone)
    assert message.body.startswith("Hi Priya, Seema's Consultation")
    assert message.recipient_name == "Seema"


# --- Sending ----------------------------------------------------------------------------


async def test_the_worker_sends_and_follows_delivery(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    phone = random_e164()
    await _book(api, headers, tenant, staff_id, phone)
    sender = FakeSmsSender(reported=DeliveryState.PENDING)
    ctx = {"sessions": app_sessions, "sms_sender": sender}

    await send_messages(ctx)
    [handed] = await _texts(app_sessions, tenant, phone)
    sender.reported = DeliveryState.DELIVERED  # the phone's delivery report comes in
    await send_messages(ctx)
    [delivered] = await _texts(app_sessions, tenant, phone)

    assert (str(handed.id), phone) in {(sent[0], sent[1]) for sent in sender.sent}
    assert handed.status is MessageStatus.SENDING
    assert handed.provider_message_id == f"fake-{handed.id}"
    assert handed.attempts == 1
    assert delivered.status is MessageStatus.DELIVERED
    assert delivered.sent_at is not None


async def test_without_a_phone_messages_stay_in_the_outbox(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    phone = random_e164()
    await _book(api, headers, tenant, staff_id, phone)

    await send_messages({"sessions": app_sessions, "sms_sender": OutboxOnly()})

    [message] = await _texts(app_sessions, tenant, phone)
    assert message.status is MessageStatus.NOT_SENT
    assert message.error is not None
    assert "outbox only" in message.error


async def _send_at(
    sessions: Sessions, tenant: SeededTenant, sender: FakeSmsSender, now: datetime
) -> None:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        await MessagingService(session, tenant.tenant_id, now=lambda: now).send_due(sender)


async def test_an_unreachable_phone_is_retried_then_given_up_on(app_sessions: Sessions) -> None:
    own = await seed_tenant(app_sessions)
    async with tenant_transaction(app_sessions, own.tenant_id) as session:
        await session.execute(update(Message).values(status=MessageStatus.DELIVERED))
    phone = random_e164()
    async with tenant_transaction(app_sessions, own.tenant_id) as session:
        await MessagingService(session, own.tenant_id).queue_check(phone)
    sender = FakeSmsSender(
        failures=[SmsRetryableError("Couldn't reach the phone.")] * (len(RETRY_DELAYS) + 1)
    )
    now = datetime.now(UTC)

    for delay in RETRY_DELAYS:
        await _send_at(app_sessions, own, sender, now)
        [waiting] = await _texts(app_sessions, own, phone)
        assert waiting.status is MessageStatus.QUEUED
        assert waiting.error == "Couldn't reach the phone."
        now += delay
        await _send_at(app_sessions, own, sender, now - timedelta(seconds=1))  # not yet due
    await _send_at(app_sessions, own, sender, now)

    [failed] = await _texts(app_sessions, own, phone)
    assert failed.status is MessageStatus.FAILED
    assert failed.attempts == len(RETRY_DELAYS) + 1
    assert sender.sent == []


async def test_a_wrong_number_fails_at_once(app_sessions: Sessions) -> None:
    own = await seed_tenant(app_sessions)
    async with tenant_transaction(app_sessions, own.tenant_id) as session:
        await session.execute(update(Message).values(status=MessageStatus.DELIVERED))
        await MessagingService(session, own.tenant_id).queue_check("+15550000000")
    sender = FakeSmsSender(failures=[SmsRejectedError("The phone rejected the message.")])

    await _send_at(app_sessions, own, sender, datetime.now(UTC))

    [failed] = await _texts(app_sessions, own, "+15550000000")
    assert (failed.status, failed.attempts) == (MessageStatus.FAILED, 1)


async def test_a_text_that_would_arrive_after_the_appointment_is_not_sent(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
) -> None:
    phone = random_e164()
    await _book(api, headers, tenant, staff_id, phone)
    sender = FakeSmsSender()

    await _send_at(app_sessions, tenant, sender, TEN_AM + timedelta(minutes=5))

    [message] = await _texts(app_sessions, tenant, phone)
    assert message.status is MessageStatus.FAILED
    assert message.error is not None
    assert "already started" in message.error


# --- Reminders --------------------------------------------------------------------------


async def _booking_soon(
    sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID, phone: str, *, set_ago: timedelta
) -> uuid.UUID:
    """A booking 20 hours from now, last changed `set_ago`."""
    start = (datetime.now(UTC) + timedelta(hours=20)).replace(second=0, microsecond=0)
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        customers = CustomerService(session, tenant.tenant_id)
        customer_id = (await customers.get_or_create(CustomerInput(phone=phone, name="Ravi"))).id
        booking = Booking(
            tenant_id=tenant.tenant_id,
            staff_id=staff_id,
            service_id=tenant.service_id,
            customer_id=customer_id,
            during=slot(start),
            source=BookingSource.DASHBOARD,
        )
        session.add(booking)
        await session.flush()
        await session.execute(
            text("UPDATE bookings SET updated_at = now() - CAST(:ago AS interval) WHERE id = :id"),
            {"ago": set_ago, "id": booking.id},
        )
    return booking.id


async def test_reminders_go_a_day_ahead_once(
    app_sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    booked_long_ago = random_e164()
    booked_just_now = random_e164()
    await _booking_soon(app_sessions, tenant, staff_id, booked_long_ago, set_ago=timedelta(days=3))
    other_staff = await add_bookable_staff(app_sessions, tenant)
    await _booking_soon(
        app_sessions, tenant, other_staff, booked_just_now, set_ago=timedelta(minutes=1)
    )

    await queue_reminders({"sessions": app_sessions})
    await queue_reminders({"sessions": app_sessions})

    [reminder] = await _texts(app_sessions, tenant, booked_long_ago)
    assert reminder.kind is MessageKind.REMINDER
    assert reminder.body.startswith("Hi Ravi, a reminder that your Consultation")
    assert await _texts(app_sessions, tenant, booked_just_now) == []


# --- The dashboard ------------------------------------------------------------------------


async def test_owners_list_messages_send_a_test_and_retry(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, app_sessions: Sessions
) -> None:
    phone = random_e164()

    created = await api.post(f"{MESSAGES}/test", json={"phone": phone}, headers=headers)
    listed = await api.get(MESSAGES, params={"status": "queued"}, headers=headers)
    too_soon = await api.post(f"{MESSAGES}/{created.json()['id']}/retry", headers=headers)
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        await session.execute(
            update(Message)
            .where(Message.to_phone == phone)
            .values(status=MessageStatus.FAILED, error="Phone off", attempts=6)
        )
    retried = await api.post(f"{MESSAGES}/{created.json()['id']}/retry", headers=headers)
    sender = await api.get(f"{MESSAGES}/sender", headers=headers)

    assert created.status_code == 201
    assert created.json()["kind"] == "test"
    assert created.json()["status"] == "queued"
    assert phone in [message["to_phone"] for message in listed.json()]
    assert {message["status"] for message in listed.json()} == {"queued"}
    assert too_soon.status_code == 422
    assert retried.status_code == 200
    assert (retried.json()["status"], retried.json()["attempts"]) == ("queued", 0)
    assert retried.json()["error"] is None
    assert sender.json()["provider"] == "outbox"
    assert sender.json()["sends"] is False


async def test_a_test_needs_a_number_with_its_country_code(
    api: httpx2.AsyncClient, headers: Headers
) -> None:
    response = await api.post(f"{MESSAGES}/test", json={"phone": "98765 43210"}, headers=headers)

    assert response.status_code == 422


async def test_staff_cannot_read_patients_texts(
    api: httpx2.AsyncClient, integration_settings: Settings, tenant: SeededTenant
) -> None:
    staff = auth(integration_settings, tenant, Role.STAFF, tenant.staff_id)

    response = await api.get(MESSAGES, headers=staff)

    assert response.status_code == 403


async def test_messages_never_cross_clinics(
    api: httpx2.AsyncClient, integration_settings: Settings, app_sessions: Sessions
) -> None:
    other = await seed_tenant(app_sessions)
    async with tenant_transaction(app_sessions, other.tenant_id) as session:
        theirs = await session.scalar(select(func.count()).select_from(Message))

    response = await api.get(MESSAGES, headers=auth(integration_settings, other))

    assert theirs == 1
    assert len(response.json()) == 1
