"""Catalog, working hours and time off through the REST API."""

import uuid
from datetime import UTC, datetime, timedelta

import httpx2
import pytest

from receptionist.core.config import Settings
from tests.integration.api_helpers import Headers, auth, next_monday_at
from tests.integration.factories import SeededTenant, Sessions, add_bookable_staff, seed_tenant

API = "/api/v1"
MONDAY = next_monday_at(9)


@pytest.fixture(scope="module")
async def tenant(app_sessions: Sessions) -> SeededTenant:
    return await seed_tenant(app_sessions)


@pytest.fixture
def headers(integration_settings: Settings, tenant: SeededTenant) -> Headers:
    return auth(integration_settings, tenant)


@pytest.fixture
async def staff_id(app_sessions: Sessions, tenant: SeededTenant) -> uuid.UUID:
    return await add_bookable_staff(app_sessions, tenant)


async def test_owner_can_build_a_catalog_from_nothing(
    api: httpx2.AsyncClient, headers: Headers
) -> None:
    """The full setup path a new business follows, ending with a bookable slot."""
    service = await api.post(
        f"{API}/services",
        json={"name": f"Cut {uuid.uuid4().hex}", "duration_minutes": 45},
        headers=headers,
    )
    assert service.status_code == 201
    staff = await api.post(f"{API}/staff", json={"display_name": "Meera"}, headers=headers)
    assert staff.status_code == 201
    new_staff, service_id = staff.json()["id"], service.json()["id"]
    week = [{"weekday": day, "start_time": "09:00", "end_time": "17:00"} for day in range(1, 8)]

    assigned = await api.put(
        f"{API}/staff/{new_staff}/services", json={"service_ids": [service_id]}, headers=headers
    )
    hours = await api.put(f"{API}/hours/{new_staff}", json={"shifts": week}, headers=headers)
    availability = await api.get(
        f"{API}/availability",
        params={"service_id": service_id, "day": MONDAY.date().isoformat()},
        headers=headers,
    )

    assert assigned.json()["service_ids"] == [service_id]
    assert len(hours.json()["shifts"]) == 7
    assert availability.json()["duration_minutes"] == 45
    assert availability.json()["slots"][0]["staff_id"] == new_staff


async def test_duplicate_service_name_is_a_conflict(
    api: httpx2.AsyncClient, headers: Headers
) -> None:
    body = {"name": f"Scan {uuid.uuid4().hex}", "duration_minutes": 30}
    await api.post(f"{API}/services", json=body, headers=headers)

    response = await api.post(f"{API}/services", json=body, headers=headers)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"


async def test_updates_are_partial(api: httpx2.AsyncClient, headers: Headers) -> None:
    created = await api.post(
        f"{API}/services",
        json={"name": f"Peel {uuid.uuid4().hex}", "duration_minutes": 30},
        headers=headers,
    )

    updated = await api.patch(
        f"{API}/services/{created.json()['id']}", json={"duration_minutes": 60}, headers=headers
    )

    assert updated.json()["duration_minutes"] == 60
    assert updated.json()["name"] == created.json()["name"]


async def test_assigning_an_unknown_service_is_rejected(
    api: httpx2.AsyncClient, headers: Headers, staff_id: uuid.UUID
) -> None:
    response = await api.put(
        f"{API}/staff/{staff_id}/services",
        json={"service_ids": [str(uuid.uuid4())]},
        headers=headers,
    )

    assert response.status_code == 404


async def test_tenant_can_be_updated(api: httpx2.AsyncClient, headers: Headers) -> None:
    response = await api.patch(f"{API}/tenant", json={"timezone": "UTC"}, headers=headers)

    assert response.status_code == 200
    assert response.json()["timezone"] == "UTC"


async def test_unknown_timezone_is_rejected(api: httpx2.AsyncClient, headers: Headers) -> None:
    response = await api.patch(f"{API}/tenant", json={"timezone": "Mars/Olympus"}, headers=headers)

    assert response.status_code == 422


async def test_replacing_hours_removes_the_old_ones(
    api: httpx2.AsyncClient, headers: Headers, staff_id: uuid.UUID
) -> None:
    shifts = [{"weekday": 1, "start_time": "10:00", "end_time": "12:00"}]

    response = await api.put(f"{API}/hours/{staff_id}", json={"shifts": shifts}, headers=headers)

    assert [s["weekday"] for s in response.json()["shifts"]] == [1]
    assert response.json()["shifts"][0]["start_time"] == "10:00:00"


@pytest.mark.parametrize(
    "shifts",
    [
        [{"weekday": 1, "start_time": "12:00", "end_time": "09:00"}],
        [{"weekday": 8, "start_time": "09:00", "end_time": "12:00"}],
        [{"weekday": 1, "start_time": "09:00+05:30", "end_time": "12:00"}],
        [
            {"weekday": 1, "start_time": "09:00", "end_time": "12:00"},
            {"weekday": 1, "start_time": "11:00", "end_time": "13:00"},
        ],
    ],
    ids=["ends-before-start", "bad-weekday", "has-utc-offset", "overlapping"],
)
async def test_invalid_hours_are_rejected(
    shifts: list[dict[str, object]],
    api: httpx2.AsyncClient,
    headers: Headers,
    staff_id: uuid.UUID,
) -> None:
    response = await api.put(f"{API}/hours/{staff_id}", json={"shifts": shifts}, headers=headers)

    assert response.status_code == 422


async def test_past_time_off_is_not_listed(
    api: httpx2.AsyncClient, headers: Headers, staff_id: uuid.UUID
) -> None:
    long_ago = datetime.now(UTC) - timedelta(days=30)
    await api.post(
        f"{API}/hours/{staff_id}/time-off",
        json={"start": long_ago.isoformat(), "end": (long_ago + timedelta(hours=1)).isoformat()},
        headers=headers,
    )

    assert (await api.get(f"{API}/hours/{staff_id}/time-off", headers=headers)).json() == []
