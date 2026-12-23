"""Who may do what: the role matrix, and cross-tenant attempts through the API."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

import httpx2
import pytest

from receptionist.core.config import Settings
from receptionist.core.security import Role
from tests.integration.api_helpers import Headers, auth, booking_body, next_monday_at
from tests.integration.factories import SeededTenant, Sessions, add_bookable_staff, seed_tenant

API = "/api/v1"
DAY = next_monday_at(9)
WINDOW = {"start": DAY.isoformat(), "end": (DAY + timedelta(hours=9)).isoformat()}


@dataclass(frozen=True)
class World:
    """Tenant A with one booking per staff member, and tenant B, a separate business."""

    a: SeededTenant
    b: SeededTenant
    own_staff: uuid.UUID  # the staff member logged in as role=staff
    other_staff: uuid.UUID  # their colleague
    other_booking: str  # the colleague's booking
    b_staff: uuid.UUID
    b_booking: str


@pytest.fixture(scope="module")
async def world(
    api: httpx2.AsyncClient, integration_settings: Settings, app_sessions: Sessions
) -> World:
    a, b = await seed_tenant(app_sessions), await seed_tenant(app_sessions)
    own_staff = await add_bookable_staff(app_sessions, a)
    other_staff = await add_bookable_staff(app_sessions, a)
    b_staff = await add_bookable_staff(app_sessions, b)
    owner_a, owner_b = auth(integration_settings, a), auth(integration_settings, b)

    await api.post(
        f"{API}/bookings", json=booking_body(a, own_staff, next_monday_at(11)), headers=owner_a
    )
    other = await api.post(
        f"{API}/bookings", json=booking_body(a, other_staff, next_monday_at(12)), headers=owner_a
    )
    foreign = await api.post(
        f"{API}/bookings", json=booking_body(b, b_staff, next_monday_at(12)), headers=owner_b
    )
    return World(a, b, own_staff, other_staff, other.json()["id"], b_staff, foreign.json()["id"])


@pytest.fixture
def headers_for(integration_settings: Settings, world: World) -> Callable[[Role], Headers]:
    def make(role: Role) -> Headers:
        staff_id = world.own_staff if role is Role.STAFF else None
        return auth(integration_settings, world.a, role, staff_id)

    return make


# --- Role matrix --------------------------------------------------------------------
# (method, path template, json body). Expected: which roles get through the role check.
# "Get through" means anything but 403; validation errors still prove access was granted.

ALL_ROLES = {Role.OWNER, Role.MANAGER, Role.STAFF}
OWNER_ONLY = {Role.OWNER}
OWNER_AND_MANAGER = {Role.OWNER, Role.MANAGER}
NEW_SERVICE = {"name": "x", "duration_minutes": 0}  # invalid on purpose: writes nothing

ROUTES = [
    ("GET", "/auth/me", None, ALL_ROLES),
    ("GET", "/tenant", None, ALL_ROLES),
    ("PATCH", "/tenant", {"name": ""}, OWNER_ONLY),
    ("GET", "/staff", None, ALL_ROLES),
    ("POST", "/staff", {"display_name": ""}, OWNER_ONLY),
    ("PATCH", "/staff/{other_staff}", {"display_name": ""}, OWNER_ONLY),
    ("PUT", "/staff/{other_staff}/services", {"service_ids": "x"}, OWNER_ONLY),
    ("GET", "/services", None, ALL_ROLES),
    ("POST", "/services", NEW_SERVICE, OWNER_ONLY),
    ("PATCH", "/services/{service}", {"duration_minutes": 0}, OWNER_ONLY),
    ("PUT", "/hours/{other_staff}", {"shifts": "x"}, OWNER_AND_MANAGER),
    ("POST", "/hours/{other_staff}/time-off", {"start": "x"}, OWNER_AND_MANAGER),
    ("DELETE", "/hours/{other_staff}/time-off/{random}", None, OWNER_AND_MANAGER),
    ("GET", "/hours/{other_staff}", None, OWNER_AND_MANAGER),
    ("GET", "/hours/{other_staff}/time-off", None, OWNER_AND_MANAGER),
    ("GET", "/hours/{own_staff}", None, ALL_ROLES),
    ("POST", "/bookings", {"start": "x"}, OWNER_AND_MANAGER),
    ("POST", "/bookings/{random}/reschedule", {"start": "x"}, OWNER_AND_MANAGER),
    ("POST", "/bookings/{random}/cancel", None, OWNER_AND_MANAGER),
    ("POST", "/bookings/{random}/change-requests", {"kind": "x"}, {Role.STAFF}),
    ("GET", "/booking-change-requests", None, ALL_ROLES),
    ("POST", "/booking-change-requests/{random}/approve", {}, OWNER_AND_MANAGER),
    ("POST", "/booking-change-requests/{random}/reject", {}, OWNER_AND_MANAGER),
    ("GET", "/calls?start=2030-01-01T00:00:00Z&end=2030-01-02T00:00:00Z", None, OWNER_AND_MANAGER),
    ("GET", "/calls/{random}", None, OWNER_AND_MANAGER),
    ("GET", "/calls/{random}/events", None, OWNER_AND_MANAGER),
    ("GET", "/handoffs", None, OWNER_AND_MANAGER),
    ("POST", "/handoffs/{random}/claim", None, OWNER_AND_MANAGER),
    ("POST", "/handoffs/{random}/resolve", {}, OWNER_AND_MANAGER),
    (
        "GET",
        "/analytics/summary?start=2030-01-01T00:00:00Z&end=2030-01-02T00:00:00Z",
        None,
        OWNER_AND_MANAGER,
    ),
]


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize(
    ("method", "path", "body", "allowed"), ROUTES, ids=[f"{r[0]} {r[1]}" for r in ROUTES]
)
async def test_role_matrix(
    method: str,
    path: str,
    body: dict[str, object] | None,
    allowed: set[Role],
    role: Role,
    api: httpx2.AsyncClient,
    world: World,
    headers_for: Callable[[Role], Headers],
) -> None:
    url = API + path.format(
        own_staff=world.own_staff,
        other_staff=world.other_staff,
        service=world.a.service_id,
        random=uuid.uuid4(),
    )

    response = await api.request(method, url, json=body, headers=headers_for(role))

    if role in allowed:
        assert response.status_code != 403, response.text
    else:
        assert response.status_code == 403, response.text
        assert response.json()["error"]["code"] == "forbidden"


async def test_staff_member_sees_only_their_own_record(
    api: httpx2.AsyncClient, world: World, headers_for: Callable[[Role], Headers]
) -> None:
    response = await api.get(f"{API}/staff", headers=headers_for(Role.STAFF))

    assert [s["id"] for s in response.json()] == [str(world.own_staff)]


async def test_staff_member_sees_only_their_own_bookings(
    api: httpx2.AsyncClient, world: World, headers_for: Callable[[Role], Headers]
) -> None:
    mine = await api.get(f"{API}/bookings", params=WINDOW, headers=headers_for(Role.STAFF))
    everyone = await api.get(f"{API}/bookings", params=WINDOW, headers=headers_for(Role.MANAGER))

    assert {b["staff_id"] for b in mine.json()} == {str(world.own_staff)}
    assert len(everyone.json()) > len(mine.json())


async def test_staff_member_cannot_ask_for_a_colleagues_bookings(
    api: httpx2.AsyncClient, world: World, headers_for: Callable[[Role], Headers]
) -> None:
    response = await api.get(
        f"{API}/bookings",
        params={**WINDOW, "staff_id": str(world.other_staff)},
        headers=headers_for(Role.STAFF),
    )

    assert response.status_code == 403


async def test_staff_member_availability_is_pinned_to_themselves(
    api: httpx2.AsyncClient, world: World, headers_for: Callable[[Role], Headers]
) -> None:
    params = {"service_id": str(world.a.service_id), "day": DAY.date().isoformat()}

    response = await api.get(f"{API}/availability", params=params, headers=headers_for(Role.STAFF))
    colleague = await api.get(
        f"{API}/availability",
        params={**params, "staff_id": str(world.other_staff)},
        headers=headers_for(Role.STAFF),
    )

    assert {s["staff_id"] for s in response.json()["slots"]} == {str(world.own_staff)}
    assert colleague.status_code == 403


# --- Requirement 2, through the API: tenant A's token, tenant B's ids ----------------


def _cross_tenant_requests(world: World) -> list[tuple[str, str, dict[str, object] | None]]:
    start = next_monday_at(14).isoformat()
    return [
        ("PATCH", f"/staff/{world.b_staff}", {"display_name": "Hijacked"}),
        ("PUT", f"/staff/{world.b_staff}/services", {"service_ids": []}),
        ("PATCH", f"/services/{world.b.service_id}", {"duration_minutes": 5}),
        ("GET", f"/hours/{world.b_staff}", None),
        ("PUT", f"/hours/{world.b_staff}", {"shifts": []}),
        ("GET", f"/hours/{world.b_staff}/time-off", None),
        (
            "POST",
            f"/hours/{world.b_staff}/time-off",
            {"start": start, "end": next_monday_at(15).isoformat()},
        ),
        ("POST", f"/bookings/{world.b_booking}/reschedule", {"start": start}),
        ("POST", f"/bookings/{world.b_booking}/cancel", None),
    ]


async def test_another_tenants_ids_are_simply_not_found(
    api: httpx2.AsyncClient, world: World, headers_for: Callable[[Role], Headers]
) -> None:
    for method, path, body in _cross_tenant_requests(world):
        response = await api.request(method, API + path, json=body, headers=headers_for(Role.OWNER))
        assert response.status_code == 404, f"{method} {path}: {response.text}"


async def test_cross_tenant_attempts_changed_nothing(
    api: httpx2.AsyncClient,
    integration_settings: Settings,
    world: World,
    headers_for: Callable[[Role], Headers],
) -> None:
    for method, path, body in _cross_tenant_requests(world):
        await api.request(method, API + path, json=body, headers=headers_for(Role.OWNER))

    owner_b = auth(integration_settings, world.b)
    bookings = await api.get(f"{API}/bookings", params=WINDOW, headers=owner_b)
    hours = await api.get(f"{API}/hours/{world.b_staff}", headers=owner_b)

    target = next(b for b in bookings.json() if b["id"] == world.b_booking)
    assert target["status"] == "confirmed"
    assert len(hours.json()["shifts"]) == 7


async def test_booking_with_another_tenants_ids_is_not_found(
    api: httpx2.AsyncClient, world: World, headers_for: Callable[[Role], Headers]
) -> None:
    owner = headers_for(Role.OWNER)
    start = next_monday_at(13)

    foreign_service = await api.post(
        f"{API}/bookings",
        json={
            **booking_body(world.a, world.own_staff, start),
            "service_id": str(world.b.service_id),
        },
        headers=owner,
    )
    foreign_staff = await api.post(
        f"{API}/bookings",
        json=booking_body(world.a, world.b_staff, start),
        headers=owner,
    )

    assert foreign_service.status_code == 404
    assert foreign_staff.status_code == 404


async def test_availability_for_another_tenants_records_is_not_found(
    api: httpx2.AsyncClient, world: World, headers_for: Callable[[Role], Headers]
) -> None:
    owner = headers_for(Role.OWNER)
    day = DAY.date().isoformat()

    foreign_service = await api.get(
        f"{API}/availability",
        params={"service_id": str(world.b.service_id), "day": day},
        headers=owner,
    )
    foreign_staff = await api.get(
        f"{API}/availability",
        params={"service_id": str(world.a.service_id), "day": day, "staff_id": str(world.b_staff)},
        headers=owner,
    )

    assert foreign_service.status_code == 404
    assert foreign_staff.status_code == 404


async def test_lists_only_ever_contain_the_callers_tenant(
    api: httpx2.AsyncClient, world: World, headers_for: Callable[[Role], Headers]
) -> None:
    owner = headers_for(Role.OWNER)

    staff = await api.get(f"{API}/staff", headers=owner)
    services = await api.get(f"{API}/services", headers=owner)
    bookings = await api.get(f"{API}/bookings", params=WINDOW, headers=owner)

    assert str(world.b_staff) not in {s["id"] for s in staff.json()}
    assert str(world.b.service_id) not in {s["id"] for s in services.json()}
    assert world.b_booking not in {b["id"] for b in bookings.json()}


async def test_body_cannot_name_a_tenant(
    api: httpx2.AsyncClient, world: World, headers_for: Callable[[Role], Headers]
) -> None:
    """The tenant comes from the token. A tenant_id in a body is rejected, not ignored."""
    response = await api.post(
        f"{API}/staff",
        json={"display_name": "Planted", "tenant_id": str(world.b.tenant_id)},
        headers=headers_for(Role.OWNER),
    )

    assert response.status_code == 422


async def test_query_string_cannot_name_a_tenant(
    api: httpx2.AsyncClient, world: World, headers_for: Callable[[Role], Headers]
) -> None:
    response = await api.get(
        f"{API}/tenant",
        params={"tenant_id": str(world.b.tenant_id)},
        headers=headers_for(Role.OWNER),
    )

    assert response.json()["id"] == str(world.a.tenant_id)
