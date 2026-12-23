"""Staff ask to cancel or move their bookings; nothing changes until a manager approves."""

import asyncio
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx2
import pytest

from receptionist.core.config import Settings
from receptionist.core.security import Principal, Role, create_access_token
from receptionist.modules.tenancy.service import provision_user
from tests.integration.api_helpers import Headers, auth, booking_body, next_monday_at
from tests.integration.factories import SeededTenant, Sessions, add_bookable_staff, seed_tenant

API = "/api/v1"
QUEUE = f"{API}/booking-change-requests"
TEN_AM = next_monday_at(10)
NOON = next_monday_at(12)


@dataclass(frozen=True)
class Scene:
    tenant: SeededTenant
    staff_id: uuid.UUID
    staff: Headers
    manager: Headers
    booking_id: str


async def _staff_login(
    settings: Settings, sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID
) -> Headers:
    user_id = await provision_user(
        sessions,
        tenant_id=tenant.tenant_id,
        email=f"staff-{uuid.uuid4().hex}@example.com",
        password="a-long-enough-password",
        role=Role.STAFF,
        staff_id=staff_id,
    )
    principal = Principal(user_id, tenant.tenant_id, Role.STAFF, staff_id)
    return {"Authorization": f"Bearer {create_access_token(principal, settings)}"}


@pytest.fixture(scope="module")
async def tenant(app_sessions: Sessions) -> SeededTenant:
    return await seed_tenant(app_sessions)


@pytest.fixture
async def scene(
    api: httpx2.AsyncClient,
    integration_settings: Settings,
    app_sessions: Sessions,
    tenant: SeededTenant,
) -> Scene:
    """A staff member with one booking at 10:00, and a manager."""
    staff_id = await add_bookable_staff(app_sessions, tenant)
    staff = await _staff_login(integration_settings, app_sessions, tenant, staff_id)
    manager = auth(integration_settings, tenant, Role.MANAGER)
    booked = await api.post(
        f"{API}/bookings", json=booking_body(tenant, staff_id, TEN_AM), headers=manager
    )
    assert booked.status_code == 201, booked.text
    return Scene(tenant, staff_id, staff, manager, booked.json()["id"])


def _code(response: httpx2.Response) -> str:
    code: str = response.json()["error"]["code"]
    return code


async def _request_move(
    api: httpx2.AsyncClient, scene: Scene, start: datetime = NOON
) -> httpx2.Response:
    return await api.post(
        f"{API}/bookings/{scene.booking_id}/change-requests",
        json={"kind": "reschedule", "start": start.isoformat(), "reason": "Clinic training"},
        headers=scene.staff,
    )


async def _request_cancel(api: httpx2.AsyncClient, scene: Scene) -> httpx2.Response:
    return await api.post(
        f"{API}/bookings/{scene.booking_id}/change-requests",
        json={"kind": "cancel"},
        headers=scene.staff,
    )


async def _booking(api: httpx2.AsyncClient, scene: Scene) -> dict[str, str]:
    """The booking as the manager sees it, whatever its status or time."""
    response = await api.get(
        f"{API}/bookings",
        params={
            "start": (TEN_AM - timedelta(hours=2)).isoformat(),
            "end": (NOON + timedelta(hours=4)).isoformat(),
            "staff_id": str(scene.staff_id),
        },
        headers=scene.manager,
    )
    found: dict[str, str] = next(b for b in response.json() if b["id"] == scene.booking_id)
    return found


async def _decide(
    api: httpx2.AsyncClient, scene: Scene, request_id: str, decision: str, note: str | None = None
) -> httpx2.Response:
    return await api.post(
        f"{QUEUE}/{request_id}/{decision}", json={"note": note}, headers=scene.manager
    )


# --- The approval flow --------------------------------------------------------------


async def test_cancel_request_changes_nothing_until_approved(
    api: httpx2.AsyncClient, scene: Scene
) -> None:
    created = await _request_cancel(api, scene)

    assert created.status_code == 201
    assert created.json()["status"] == "pending"
    assert (await _booking(api, scene))["status"] == "confirmed"

    approved = await _decide(api, scene, created.json()["id"], "approve")

    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    assert approved.json()["decided_at"] is not None
    assert (await _booking(api, scene))["status"] == "cancelled"


async def test_move_request_changes_nothing_until_approved(
    api: httpx2.AsyncClient, scene: Scene
) -> None:
    created = await _request_move(api, scene)

    assert datetime.fromisoformat((await _booking(api, scene))["start"]) == TEN_AM

    approved = await _decide(api, scene, created.json()["id"], "approve")
    moved = await _booking(api, scene)

    assert approved.status_code == 200
    assert datetime.fromisoformat(moved["start"]) == NOON
    assert datetime.fromisoformat(moved["end"]) == NOON + timedelta(minutes=30)


async def test_rejecting_leaves_the_booking_alone_and_records_why(
    api: httpx2.AsyncClient, scene: Scene
) -> None:
    created = await _request_cancel(api, scene)

    rejected = await _decide(
        api, scene, created.json()["id"], "reject", note="We are short-staffed"
    )

    assert rejected.json()["status"] == "rejected"
    assert rejected.json()["decision_note"] == "We are short-staffed"
    assert (await _booking(api, scene))["status"] == "confirmed"


async def test_a_new_request_is_allowed_after_a_rejection(
    api: httpx2.AsyncClient, scene: Scene
) -> None:
    first = await _request_cancel(api, scene)
    await _decide(api, scene, first.json()["id"], "reject")

    assert (await _request_cancel(api, scene)).status_code == 201


# --- Who can ask, and for what ------------------------------------------------------


async def test_staff_cannot_ask_about_a_colleagues_booking(
    api: httpx2.AsyncClient,
    integration_settings: Settings,
    app_sessions: Sessions,
    scene: Scene,
) -> None:
    colleague = await add_bookable_staff(app_sessions, scene.tenant)
    headers = await _staff_login(integration_settings, app_sessions, scene.tenant, colleague)

    response = await api.post(
        f"{API}/bookings/{scene.booking_id}/change-requests",
        json={"kind": "cancel"},
        headers=headers,
    )

    assert response.status_code == 403


async def test_staff_still_cannot_change_a_booking_directly(
    api: httpx2.AsyncClient, scene: Scene
) -> None:
    cancel = await api.post(f"{API}/bookings/{scene.booking_id}/cancel", headers=scene.staff)
    move = await api.post(
        f"{API}/bookings/{scene.booking_id}/reschedule",
        json={"start": NOON.isoformat()},
        headers=scene.staff,
    )

    assert cancel.status_code == move.status_code == 403
    assert (await _booking(api, scene))["status"] == "confirmed"


async def test_staff_cannot_approve_their_own_request(
    api: httpx2.AsyncClient, scene: Scene
) -> None:
    created = await _request_cancel(api, scene)

    response = await api.post(
        f"{QUEUE}/{created.json()['id']}/approve", json={}, headers=scene.staff
    )

    assert response.status_code == 403
    assert (await _booking(api, scene))["status"] == "confirmed"


@pytest.mark.parametrize(
    "body",
    [{"kind": "reschedule"}, {"kind": "cancel", "start": TEN_AM.isoformat()}, {"kind": "swap"}],
    ids=["move-without-time", "cancel-with-time", "unknown-kind"],
)
async def test_malformed_requests_are_rejected(
    body: dict[str, str], api: httpx2.AsyncClient, scene: Scene
) -> None:
    response = await api.post(
        f"{API}/bookings/{scene.booking_id}/change-requests", json=body, headers=scene.staff
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("start", "code"),
    [
        (next_monday_at(20), "outside_hours"),
        (next_monday_at(10) - timedelta(days=365), "in_the_past"),
    ],
    ids=["outside-hours", "in-the-past"],
)
async def test_a_move_that_could_never_work_is_refused_immediately(
    start: datetime, code: str, api: httpx2.AsyncClient, scene: Scene
) -> None:
    assert _code(await _request_move(api, scene, start)) == code


async def test_cancelled_booking_cannot_be_asked_about(
    api: httpx2.AsyncClient, scene: Scene
) -> None:
    await api.post(f"{API}/bookings/{scene.booking_id}/cancel", headers=scene.manager)

    assert _code(await _request_cancel(api, scene)) == "booking_not_active"


# --- One open request, one decision -------------------------------------------------


async def test_only_one_request_can_be_open_at_a_time(
    api: httpx2.AsyncClient, scene: Scene
) -> None:
    await _request_cancel(api, scene)

    second = await _request_move(api, scene)

    assert second.status_code == 409
    assert _code(second) == "change_request_pending"


async def test_simultaneous_requests_create_only_one(api: httpx2.AsyncClient, scene: Scene) -> None:
    responses = await asyncio.gather(*(_request_cancel(api, scene) for _ in range(10)))

    assert Counter(r.status_code for r in responses) == {201: 1, 409: 9}


async def test_a_request_can_only_be_decided_once(api: httpx2.AsyncClient, scene: Scene) -> None:
    created = await _request_cancel(api, scene)
    await _decide(api, scene, created.json()["id"], "reject")

    again = await _decide(api, scene, created.json()["id"], "approve")

    assert again.status_code == 409
    assert _code(again) == "change_request_closed"
    assert (await _booking(api, scene))["status"] == "confirmed"


async def test_simultaneous_approvals_apply_once(api: httpx2.AsyncClient, scene: Scene) -> None:
    created = await _request_move(api, scene)

    responses = await asyncio.gather(
        *(_decide(api, scene, created.json()["id"], "approve") for _ in range(5))
    )

    assert Counter(r.status_code for r in responses) == {200: 1, 409: 4}


async def test_approve_racing_reject_has_one_outcome(api: httpx2.AsyncClient, scene: Scene) -> None:
    created = await _request_cancel(api, scene)
    request_id = created.json()["id"]

    responses = await asyncio.gather(
        _decide(api, scene, request_id, "approve"), _decide(api, scene, request_id, "reject")
    )

    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = next(r for r in responses if r.status_code == 200).json()["status"]
    expected = "cancelled" if winner == "approved" else "confirmed"
    assert (await _booking(api, scene))["status"] == expected


# --- The world changes while a request waits ----------------------------------------


async def test_approval_fails_cleanly_if_the_slot_was_taken_meanwhile(
    api: httpx2.AsyncClient, scene: Scene
) -> None:
    created = await _request_move(api, scene)
    taken = await api.post(
        f"{API}/bookings",
        json=booking_body(scene.tenant, scene.staff_id, NOON),
        headers=scene.manager,
    )
    assert taken.status_code == 201  # a request does not reserve the time

    approved = await _decide(api, scene, created.json()["id"], "approve")

    assert _code(approved) == "slot_taken"
    assert datetime.fromisoformat((await _booking(api, scene))["start"]) == TEN_AM
    queue = await api.get(QUEUE, params={"status": "pending"}, headers=scene.manager)
    assert created.json()["id"] in {r["id"] for r in queue.json()}
    rejected = await _decide(api, scene, created.json()["id"], "reject")
    assert rejected.status_code == 200


async def test_cancelling_a_booking_closes_its_open_request(
    api: httpx2.AsyncClient, scene: Scene
) -> None:
    created = await _request_move(api, scene)

    await api.post(f"{API}/bookings/{scene.booking_id}/cancel", headers=scene.manager)

    queue = await api.get(QUEUE, params={"status": "rejected"}, headers=scene.manager)
    closed = next(r for r in queue.json() if r["id"] == created.json()["id"])
    assert closed["decided_by"] is None
    assert closed["decision_note"] == "The booking was cancelled."
    assert _code(await _decide(api, scene, created.json()["id"], "approve")) == (
        "change_request_closed"
    )


# --- The queue ----------------------------------------------------------------------


async def test_managers_see_the_queue_and_staff_see_only_their_own(
    api: httpx2.AsyncClient,
    integration_settings: Settings,
    app_sessions: Sessions,
    scene: Scene,
) -> None:
    mine = await _request_cancel(api, scene)
    colleague = await add_bookable_staff(app_sessions, scene.tenant)
    colleague_login = await _staff_login(
        integration_settings, app_sessions, scene.tenant, colleague
    )
    booked = await api.post(
        f"{API}/bookings",
        json=booking_body(scene.tenant, colleague, TEN_AM),
        headers=scene.manager,
    )
    theirs = await api.post(
        f"{API}/bookings/{booked.json()['id']}/change-requests",
        json={"kind": "cancel"},
        headers=colleague_login,
    )

    as_staff = await api.get(QUEUE, headers=scene.staff)
    as_manager = await api.get(QUEUE, params={"status": "pending"}, headers=scene.manager)

    assert [r["id"] for r in as_staff.json()] == [mine.json()["id"]]
    ids = {r["id"] for r in as_manager.json()}
    assert {mine.json()["id"], theirs.json()["id"]} <= ids


async def test_the_queue_shows_the_booking_each_request_is_about(
    api: httpx2.AsyncClient, scene: Scene
) -> None:
    """A manager decides from the list, so it must say whose booking and when."""
    asked = await _request_move(api, scene)

    queue = await api.get(QUEUE, params={"status": "pending"}, headers=scene.manager)

    [listed] = [r for r in queue.json() if r["id"] == asked.json()["id"]]
    booking = listed["booking"]
    assert booking["id"] == scene.booking_id
    assert booking["staff_id"] == str(scene.staff_id)
    assert datetime.fromisoformat(booking["start"]) == TEN_AM
    assert booking["customer_name"] == "Asha"
    assert booking["customer_phone"].startswith("+")


# --- Tenant isolation ---------------------------------------------------------------


async def test_another_tenants_manager_cannot_see_or_decide_a_request(
    api: httpx2.AsyncClient,
    integration_settings: Settings,
    app_sessions: Sessions,
    scene: Scene,
) -> None:
    created = await _request_cancel(api, scene)
    other = await seed_tenant(app_sessions)
    outsider = auth(integration_settings, other, Role.MANAGER)

    queue = await api.get(QUEUE, headers=outsider)
    approve = await api.post(f"{QUEUE}/{created.json()['id']}/approve", json={}, headers=outsider)
    reject = await api.post(f"{QUEUE}/{created.json()['id']}/reject", json={}, headers=outsider)

    assert created.json()["id"] not in {r["id"] for r in queue.json()}
    assert approve.status_code == reject.status_code == 404
    assert (await _booking(api, scene))["status"] == "confirmed"


async def test_another_tenants_staff_cannot_ask_about_a_booking(
    api: httpx2.AsyncClient,
    integration_settings: Settings,
    app_sessions: Sessions,
    scene: Scene,
) -> None:
    other = await seed_tenant(app_sessions)
    other_staff = await add_bookable_staff(app_sessions, other)
    headers = await _staff_login(integration_settings, app_sessions, other, other_staff)

    response = await api.post(
        f"{API}/bookings/{scene.booking_id}/change-requests",
        json={"kind": "cancel"},
        headers=headers,
    )

    assert response.status_code == 404


# --- Managers can now edit hours and time off ----------------------------------------


async def test_manager_can_edit_hours_and_time_off(api: httpx2.AsyncClient, scene: Scene) -> None:
    shifts = [{"weekday": 1, "start_time": "10:00", "end_time": "12:00"}]
    body = {"start": NOON.isoformat(), "end": (NOON + timedelta(hours=1)).isoformat()}

    hours = await api.put(
        f"{API}/hours/{scene.staff_id}", json={"shifts": shifts}, headers=scene.manager
    )
    created = await api.post(
        f"{API}/hours/{scene.staff_id}/time-off", json=body, headers=scene.manager
    )
    removed = await api.delete(
        f"{API}/hours/{scene.staff_id}/time-off/{created.json()['id']}", headers=scene.manager
    )

    assert hours.status_code == 200
    assert created.status_code == 201
    assert removed.status_code == 204
