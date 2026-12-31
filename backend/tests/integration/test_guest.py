"""Guest visits: a sample clinic of one's own, its limits, and its deletion."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx2
import pytest
from redis.asyncio import Redis
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.ext.asyncio import AsyncEngine

from receptionist.core.config import Settings
from receptionist.core.db import tenant_transaction
from receptionist.integrations.messaging.fake import FakeSmsSender
from receptionist.main import create_app
from receptionist.modules.calls.models import Call, Handoff, HandoffStatus
from receptionist.modules.guest.sample import DOCTORS, ON_LEAVE, SAMPLE_CLINIC_NAME
from receptionist.modules.guest.service import (
    TEST_CALLS_USED_UP,
    remove_expired_guest_clinics,
    start_guest_visit,
)
from receptionist.modules.messaging.models import Message, MessageStatus
from receptionist.modules.messaging.service import MessagingService
from receptionist.modules.scheduling.models import Booking, BookingSource, TimeOff
from receptionist.modules.tenancy.repository import count_live_guest_tenants
from receptionist.modules.tenancy.service import TenancyService
from tests.integration.api_helpers import auth
from tests.integration.factories import Sessions, seed_tenant

API = "/api/v1"
KOLKATA = ZoneInfo("Asia/Kolkata")
# A Wednesday afternoon in Kolkata: late enough today for both waiting handoffs.
WEDNESDAY_3PM = datetime(2026, 3, 11, 15, 0, tzinfo=KOLKATA)


def _address() -> str:
    """A different visitor each time, so one test's visits don't count against another's."""
    return f"198.51.100.{uuid.uuid4().int % 250 + 1}-{uuid.uuid4().hex[:6]}"


@asynccontextmanager
async def _client(settings: Settings) -> AsyncIterator[httpx2.AsyncClient]:
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


async def _visit(api: httpx2.AsyncClient, address: str) -> httpx2.Response:
    return await api.post(f"{API}/auth/guest", headers={"X-Forwarded-For": address})


def _bearer(token: dict[str, object]) -> dict[str, str]:
    return {"Authorization": f"Bearer {token['access_token']}"}


async def test_a_guest_gets_a_sample_clinic_of_their_own(api: httpx2.AsyncClient) -> None:
    response = await _visit(api, _address())

    assert response.status_code == 201, response.text
    token = response.json()
    assert token["role"] == "owner"
    headers = _bearer(token)
    me = (await api.get(f"{API}/auth/me", headers=headers)).json()
    assert me["email"].endswith("@guest.invalid")
    assert me["tenant"]["name"] == SAMPLE_CLINIC_NAME
    lasts = datetime.fromisoformat(me["tenant"]["guest_until"]) - datetime.now(UTC)
    assert timedelta(hours=23) < lasts <= timedelta(hours=24)

    staff = (await api.get(f"{API}/staff", headers=headers)).json()
    assert sorted(member["display_name"] for member in staff) == sorted(d.name for d in DOCTORS)
    now = datetime.now(UTC)
    week = {"start": (now - timedelta(days=7)).isoformat(), "end": now.isoformat()}
    summary = (await api.get(f"{API}/analytics/summary", params=week, headers=headers)).json()
    assert summary["calls"] > 0
    assert summary["booked_by_agent"] > 0
    assert summary["booked_by_service"]
    coming = {"start": now.isoformat(), "end": (now + timedelta(days=14)).isoformat()}
    bookings = (await api.get(f"{API}/bookings", params=coming, headers=headers)).json()
    assert bookings


async def test_each_guest_has_their_own_clinic(api: httpx2.AsyncClient) -> None:
    first = (await _visit(api, _address())).json()
    second = (await _visit(api, _address())).json()

    assert first["tenant_id"] != second["tenant_id"]
    staff = (await api.get(f"{API}/staff", headers=_bearer(first))).json()
    assert len(staff) == len(DOCTORS)  # only their own doctors, not the other visitor's too


def _bounds(during: Range[datetime]) -> tuple[datetime, datetime]:
    """Both ends of a time range; the database never stores one without them."""
    assert during.lower is not None
    assert during.upper is not None
    return during.lower, during.upper


async def test_the_sample_clinic_keeps_the_rules_real_ones_do(
    app_sessions: Sessions, integration_settings: Settings, owner_engine: AsyncEngine
) -> None:
    async with Redis.from_url(integration_settings.redis_url.get_secret_value()) as redis:
        token = await start_guest_visit(
            app_sessions, redis, integration_settings, _address(), now=WEDNESDAY_3PM
        )
    tenant = token.tenant_id

    async with tenant_transaction(app_sessions, tenant) as session:
        calls = (await session.scalars(select(Call))).all()
        handoffs = (await session.scalars(select(Handoff))).all()
        bookings = (await session.scalars(select(Booking))).all()
        leave = (await session.scalars(select(TimeOff))).one()

    assert len(calls) > 30
    assert all(call.started_at < WEDNESDAY_3PM for call in calls)
    waiting = [handoff for handoff in handoffs if handoff.status is HandoffStatus.OPEN]
    assert len(waiting) == 2  # callers waiting for staff right now
    assert {booking.source for booking in bookings} == {
        BookingSource.AGENT,
        BookingSource.DASHBOARD,
    }
    # Nobody is booked with the doctor while they're away.
    leave_starts, leave_ends = _bounds(leave.during)
    away = [_bounds(b.during) for b in bookings if b.staff_id == leave.staff_id]
    assert all(not (starts < leave_ends and ends > leave_starts) for starts, ends in away)
    async with owner_engine.connect() as connection:
        name = await connection.scalar(
            text("SELECT display_name FROM staff WHERE id = :id"), {"id": leave.staff_id}
        )
    assert name == ON_LEAVE
    # The leave falls on days the doctor works, Thursday and Friday, so it changes something.
    assert leave_starts.astimezone(KOLKATA) == datetime(2026, 3, 12, tzinfo=KOLKATA)
    assert leave_ends.astimezone(KOLKATA) == datetime(2026, 3, 14, tzinfo=KOLKATA)

    # Today and every working day of the coming week have visits, so the calendar looks real.
    per_day: dict[int, int] = {}
    for booking in bookings:
        starts, _ = _bounds(booking.during)
        day = (starts.astimezone(KOLKATA).date() - WEDNESDAY_3PM.date()).days
        per_day[day] = per_day.get(day, 0) + 1
    working_days = [
        offset
        for offset in range(7)
        if (WEDNESDAY_3PM.date() + timedelta(days=offset)).isoweekday() != 7  # closed Sundays
    ]
    assert per_day.get(0, 0) >= 6
    assert all(per_day.get(offset, 0) >= 3 for offset in working_days)


async def test_visits_from_one_address_are_limited(integration_settings: Settings) -> None:
    settings = integration_settings.model_copy(update={"guest_clinics_per_ip_per_hour": 2})
    address = _address()
    async with _client(settings) as api:
        assert (await _visit(api, address)).status_code == 201
        assert (await _visit(api, address)).status_code == 201

        refused = await _visit(api, address)
        elsewhere = await _visit(api, _address())

    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "too_many_requests"
    assert elsewhere.status_code == 201


async def test_only_the_last_forwarded_address_counts(integration_settings: Settings) -> None:
    """Anything before the proxy's own entry is whatever the client claimed."""
    settings = integration_settings.model_copy(update={"guest_clinics_per_ip_per_hour": 1})
    address = _address()
    async with _client(settings) as api:
        first = await _visit(api, f"1.2.3.4, {address}")
        claimed_elsewhere = await _visit(api, f"5.6.7.8, {address}")

    assert first.status_code == 201
    assert claimed_elsewhere.status_code == 429


async def test_the_demo_holds_only_so_many_clinics_at_once(
    app_sessions: Sessions, integration_settings: Settings
) -> None:
    async with app_sessions() as session, session.begin():
        alive = await count_live_guest_tenants(session)
    settings = integration_settings.model_copy(update={"guest_clinics_max": max(alive, 1)})
    async with _client(settings) as api:
        if alive == 0:
            assert (await _visit(api, _address())).status_code == 201
        refused = await _visit(api, _address())

    assert refused.status_code == 429
    assert "too many visitors" in refused.json()["error"]["message"]


async def test_guest_visits_can_be_switched_off(integration_settings: Settings) -> None:
    settings = integration_settings.model_copy(update={"guest_mode": False})
    async with _client(settings) as api:
        response = await _visit(api, _address())

    assert response.status_code == 404


async def test_guests_share_a_small_daily_allowance_of_test_calls(
    app_sessions: Sessions, integration_settings: Settings
) -> None:
    settings = integration_settings.model_copy(update={"guest_test_calls_per_day": 2})
    async with Redis.from_url(settings.redis_url.get_secret_value()) as redis:
        await redis.delete(f"guest:test-calls:{datetime.now(UTC):%Y%m%d}")
    clinic = await seed_tenant(app_sessions)
    start = {"caller_phone": "+919800000101"}
    async with _client(settings) as api:
        one = _bearer((await _visit(api, _address())).json())
        another = _bearer((await _visit(api, _address())).json())
        first = await api.post(f"{API}/agent/calls", json=start, headers=one)
        second = await api.post(f"{API}/agent/calls", json=start, headers=another)
        third = await api.post(f"{API}/agent/calls", json=start, headers=one)
        real = [
            await api.post(f"{API}/agent/calls", json=start, headers=auth(settings, clinic))
            for _ in range(3)
        ]

    assert [first.status_code, second.status_code] == [201, 201]
    assert third.status_code == 429
    assert third.json()["error"]["message"] == TEST_CALLS_USED_UP
    assert [response.status_code for response in real] == [201, 201, 201]


async def test_a_sample_clinic_never_sends_a_text(
    app_sessions: Sessions, integration_settings: Settings
) -> None:
    async with Redis.from_url(integration_settings.redis_url.get_secret_value()) as redis:
        token = await start_guest_visit(app_sessions, redis, integration_settings, _address())
    phone = FakeSmsSender(sends=True)

    async with tenant_transaction(app_sessions, token.tenant_id) as session:
        handed = await MessagingService(session, token.tenant_id).send_due(phone)
    async with tenant_transaction(app_sessions, token.tenant_id) as session:
        messages = (await session.scalars(select(Message))).all()

    assert handed == 0
    assert phone.sent == []
    assert messages
    assert {message.status for message in messages} <= {
        MessageStatus.NOT_SENT,
        MessageStatus.QUEUED,  # not due yet
    }
    assert any("sample clinic" in (message.error or "") for message in messages)


async def test_expired_sample_clinics_are_deleted_with_everything_in_them(
    app_sessions: Sessions, integration_settings: Settings, owner_engine: AsyncEngine
) -> None:
    async with Redis.from_url(integration_settings.redis_url.get_secret_value()) as redis:
        expired = await start_guest_visit(
            app_sessions,
            redis,
            integration_settings,
            _address(),
            now=datetime.now(UTC) - timedelta(hours=integration_settings.guest_hours + 1),
        )
        current = await start_guest_visit(app_sessions, redis, integration_settings, _address())
    real = await seed_tenant(app_sessions)

    removed = await remove_expired_guest_clinics(app_sessions)

    assert removed >= 1
    async with owner_engine.connect() as connection:
        tables = (
            await connection.scalars(
                text(
                    "SELECT c.table_name FROM information_schema.columns c "
                    "JOIN information_schema.tables t USING (table_schema, table_name) "
                    "WHERE c.table_schema = 'public' AND c.column_name = 'tenant_id' "
                    "AND t.table_type = 'BASE TABLE'"
                )
            )
        ).all()

        async def rows(table: str, tenant: uuid.UUID) -> int:
            query = text(f"SELECT count(*) FROM {table} WHERE tenant_id = :tenant")
            return int(await connection.scalar(query, {"tenant": tenant}) or 0)

        left = {table: await rows(table, expired.tenant_id) for table in tables}
        tenants = await connection.scalar(
            text("SELECT count(*) FROM tenants WHERE id = ANY(:ids)"),
            {"ids": [expired.tenant_id, current.tenant_id, real.tenant_id]},
        )
        kept_calls = await rows("calls", current.tenant_id)
        real_rows = {table: await rows(table, real.tenant_id) for table in tables}

    assert left == dict.fromkeys(tables, 0)
    assert tenants == 2  # the current visit and the real clinic
    assert kept_calls > 0
    assert all(count > 0 for count in real_rows.values())  # seeded with a row in every table


async def test_a_real_clinic_is_never_a_guest(
    app_sessions: Sessions,
) -> None:
    clinic = await seed_tenant(app_sessions)

    async with tenant_transaction(app_sessions, clinic.tenant_id) as session:
        assert not await TenancyService(session, clinic.tenant_id).is_guest()


@pytest.mark.parametrize("forwarded", ["", "  "])
async def test_a_visit_without_a_forwarded_address_still_works(
    forwarded: str, api: httpx2.AsyncClient
) -> None:
    response = await api.post(f"{API}/auth/guest", headers={"X-Forwarded-For": forwarded})

    assert response.status_code == 201
