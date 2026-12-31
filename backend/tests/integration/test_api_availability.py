"""Availability through the REST API: what blocks a slot, and which calendar it uses."""

import uuid
from datetime import UTC, date, datetime, timedelta

import httpx2
import pytest
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.ext.asyncio import AsyncEngine

from receptionist.core.config import Settings
from receptionist.core.db import tenant_transaction
from receptionist.modules.scheduling.models import SlotHold, TimeOff
from receptionist.modules.scheduling.service import Away, SchedulingService
from tests.integration.api_helpers import Headers, auth, booking_body, next_monday_at
from tests.integration.factories import (
    SeededTenant,
    Sessions,
    add_bookable_staff,
    seed_tenant,
    slot,
)

API = "/api/v1"
MONDAY = next_monday_at(9)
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


async def _slots(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    day: datetime = MONDAY,
) -> list[datetime]:
    response = await api.get(
        f"{API}/availability",
        params={
            "service_id": str(tenant.service_id),
            "day": day.date().isoformat(),
            "staff_id": str(staff_id),
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return [datetime.fromisoformat(s["start"]) for s in response.json()["slots"]]


async def test_lists_every_start_within_the_shift(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    starts = await _slots(api, headers, tenant, staff_id)

    assert starts[0] == MONDAY
    assert starts[-1] == next_monday_at(16, 30)  # a 30 minute service must end by 17:00
    assert len(starts) == 31


async def test_a_booking_removes_only_the_slots_it_overlaps(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    await api.post(f"{API}/bookings", json=booking_body(tenant, staff_id, TEN_AM), headers=headers)

    starts = await _slots(api, headers, tenant, staff_id)

    for blocked in (TEN_AM - timedelta(minutes=15), TEN_AM, TEN_AM + timedelta(minutes=15)):
        assert blocked not in starts
    assert TEN_AM - timedelta(minutes=30) in starts
    assert TEN_AM + timedelta(minutes=30) in starts


async def test_cancelling_restores_the_slot(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    booked = await api.post(
        f"{API}/bookings", json=booking_body(tenant, staff_id, TEN_AM), headers=headers
    )
    await api.post(f"{API}/bookings/{booked.json()['id']}/cancel", headers=headers)

    assert TEN_AM in await _slots(api, headers, tenant, staff_id)


async def test_time_off_blocks_slots_until_removed(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    body = {
        "start": MONDAY.isoformat(),
        "end": (MONDAY + timedelta(hours=8)).isoformat(),
        "reason": "Training",
    }

    created = await api.post(f"{API}/hours/{staff_id}/time-off", json=body, headers=headers)
    listed = await api.get(f"{API}/hours/{staff_id}/time-off", headers=headers)
    blocked = await _slots(api, headers, tenant, staff_id)
    removed = await api.delete(
        f"{API}/hours/{staff_id}/time-off/{created.json()['id']}", headers=headers
    )
    freed = await _slots(api, headers, tenant, staff_id)

    assert created.status_code == 201
    assert [t["id"] for t in listed.json()] == [created.json()["id"]]
    assert blocked == []
    assert removed.status_code == 204
    assert len(freed) == 31


async def test_time_off_is_listed_for_the_days_asked_about(
    api: httpx2.AsyncClient, headers: Headers, staff_id: uuid.UUID
) -> None:
    midnight = MONDAY.replace(hour=0)
    body = {"start": midnight.isoformat(), "end": (midnight + timedelta(days=3)).isoformat()}
    created = await api.post(f"{API}/hours/{staff_id}/time-off", json=body, headers=headers)

    def window(start: datetime, days: int) -> dict[str, str]:
        return {"start": start.isoformat(), "end": (start + timedelta(days=days)).isoformat()}

    that_week = await api.get(f"{API}/time-off", params=window(midnight, 7), headers=headers)
    later = await api.get(
        f"{API}/time-off", params=window(midnight + timedelta(days=3), 7), headers=headers
    )
    backwards = await api.get(
        f"{API}/time-off",
        params={"start": midnight.isoformat(), "end": midnight.isoformat()},
        headers=headers,
    )
    await api.delete(f"{API}/hours/{staff_id}/time-off/{created.json()['id']}", headers=headers)

    assert created.status_code == 201
    assert that_week.status_code == 200
    [leave] = [t for t in that_week.json() if t["staff_id"] == str(staff_id)]
    assert leave["id"] == created.json()["id"]
    assert str(staff_id) not in {t["staff_id"] for t in later.json()}
    assert backwards.status_code == 422


async def test_away_means_leave_covers_the_whole_working_day(
    app_sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    monday = MONDAY.date()
    midnight = MONDAY.replace(hour=0)

    async def away(day: date) -> Away | None:
        async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
            return await SchedulingService(session, tenant.tenant_id).away_on(staff_id, day)

    async def leave(start: datetime, end: datetime) -> None:
        async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
            session.add(
                TimeOff(
                    tenant_id=tenant.tenant_id,
                    staff_id=staff_id,
                    during=Range(start, end, bounds="[)"),
                )
            )

    working = await away(monday)
    await leave(midnight + timedelta(hours=9), midnight + timedelta(hours=12))
    part_of_the_day = await away(monday)
    await leave(midnight + timedelta(hours=12), midnight + timedelta(days=3))
    # Two pieces of leave cover Monday's 9-5 only together; each covers Tuesday and Wednesday.
    tuesday = await away(monday + timedelta(days=1))
    wednesday = await away(monday + timedelta(days=2))

    assert working is None
    assert part_of_the_day is None
    assert tuesday == Away(back_on=monday + timedelta(days=3))
    assert wednesday == Away(back_on=monday + timedelta(days=3))


async def test_live_hold_hides_a_slot_but_an_expired_one_does_not(
    api: httpx2.AsyncClient,
    headers: Headers,
    tenant: SeededTenant,
    staff_id: uuid.UUID,
    app_sessions: Sessions,
    owner_engine: AsyncEngine,
) -> None:
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        session.add(
            SlotHold(
                tenant_id=tenant.tenant_id,
                staff_id=staff_id,
                service_id=tenant.service_id,
                call_id=tenant.call_id,
                during=slot(TEN_AM),
                expires_at=datetime.now(UTC) + timedelta(minutes=2),
            )
        )
    assert TEN_AM not in await _slots(api, headers, tenant, staff_id)

    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE slot_holds SET created_at = now() - interval '1 hour', "
                "expires_at = now() - interval '1 minute' WHERE staff_id = :s"
            ),
            {"s": staff_id},
        )

    assert TEN_AM in await _slots(api, headers, tenant, staff_id)


async def test_inactive_staff_are_not_offered(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    await api.patch(f"{API}/staff/{staff_id}", json={"is_active": False}, headers=headers)

    booking = await api.post(
        f"{API}/bookings", json=booking_body(tenant, staff_id, TEN_AM), headers=headers
    )

    assert await _slots(api, headers, tenant, staff_id) == []
    assert booking.json()["error"]["code"] == "service_not_offered"


async def test_slots_earlier_today_are_hidden(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    now = datetime.now(UTC)

    starts = await _slots(api, headers, tenant, staff_id, day=now)

    assert all(start >= now for start in starts)


async def test_uses_the_tenants_local_calendar(
    api: httpx2.AsyncClient, integration_settings: Settings, app_sessions: Sessions
) -> None:
    """09:00 in Kolkata is 03:30 UTC, and the 'day' parameter means the Kolkata day."""
    tenant = await seed_tenant(app_sessions)
    headers = auth(integration_settings, tenant)
    staff_id = await add_bookable_staff(app_sessions, tenant)
    await api.patch(f"{API}/tenant", json={"timezone": "Asia/Kolkata"}, headers=headers)

    response = await api.get(
        f"{API}/availability",
        params={
            "service_id": str(tenant.service_id),
            "day": MONDAY.date().isoformat(),
            "staff_id": str(staff_id),
        },
        headers=headers,
    )
    booking = await api.post(
        f"{API}/bookings",
        json=booking_body(tenant, staff_id, next_monday_at(3, 30)),
        headers=headers,
    )

    assert response.json()["timezone"] == "Asia/Kolkata"
    assert datetime.fromisoformat(response.json()["slots"][0]["start"]) == next_monday_at(3, 30)
    assert booking.status_code == 201


async def test_spans_several_days(
    api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant, staff_id: uuid.UUID
) -> None:
    response = await api.get(
        f"{API}/availability",
        params={
            "service_id": str(tenant.service_id),
            "day": MONDAY.date().isoformat(),
            "days": 3,
            "staff_id": str(staff_id),
        },
        headers=headers,
    )

    assert len(response.json()["slots"]) == 3 * 31


@pytest.mark.parametrize("days", [0, 15])
async def test_rejects_bad_ranges(
    days: int, api: httpx2.AsyncClient, headers: Headers, tenant: SeededTenant
) -> None:
    response = await api.get(
        f"{API}/availability",
        params={
            "service_id": str(tenant.service_id),
            "day": MONDAY.date().isoformat(),
            "days": days,
        },
        headers=headers,
    )

    assert response.status_code == 422
