"""What the dashboard reads: who is logged in, and the overview of how calls went."""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx2
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from receptionist.core.config import Settings
from receptionist.core.db import tenant_transaction
from receptionist.core.security import Principal, Role, create_access_token
from receptionist.modules.calls.models import CallEventType, CallStatus, HandoffReason
from receptionist.modules.calls.service import CallService, HandoffService
from receptionist.modules.tenancy.service import provision_tenant, provision_user
from tests.integration.api_helpers import Headers, auth
from tests.integration.factories import SeededTenant, Sessions, add_staff, seed_tenant

API = "/api/v1"
SUMMARY = f"{API}/analytics/summary"
PASSWORD = "a-long-enough-password"
KOLKATA = ZoneInfo("Asia/Kolkata")  # UTC+05:30 all year, so local and UTC days differ


def _email() -> str:
    return f"user-{uuid.uuid4().hex}@example.com"


def _local(day: int, hour: int, minute: int = 0, month: int = 3) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=KOLKATA)


# --- Who is logged in ---------------------------------------------------------------


async def test_me_says_who_is_logged_in_and_where(
    api: httpx2.AsyncClient, app_sessions: Sessions
) -> None:
    email = _email()
    tenant_id = await provision_tenant(
        app_sessions,
        name="Sunrise Dental",
        timezone="Asia/Kolkata",
        owner_email=email,
        owner_password=PASSWORD,
    )
    login = await api.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD})
    token = login.json()["access_token"]

    response = await api.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200, response.text
    me = response.json()
    assert me["email"] == email
    assert me["role"] == "owner"
    assert me["staff_id"] is None
    assert me["tenant"]["id"] == str(tenant_id)
    assert me["tenant"]["name"] == "Sunrise Dental"
    assert me["tenant"]["timezone"] == "Asia/Kolkata"


async def test_me_knows_which_staff_member_a_staff_login_is(
    api: httpx2.AsyncClient, app_sessions: Sessions, integration_settings: Settings
) -> None:
    tenant = await seed_tenant(app_sessions)
    [staff_id] = await add_staff(app_sessions, tenant)
    user_id = await provision_user(
        app_sessions,
        tenant_id=tenant.tenant_id,
        email=_email(),
        password=PASSWORD,
        role=Role.STAFF,
        staff_id=staff_id,
    )
    principal = Principal(user_id, tenant.tenant_id, Role.STAFF, staff_id)
    headers = {"Authorization": f"Bearer {create_access_token(principal, integration_settings)}"}

    response = await api.get(f"{API}/auth/me", headers=headers)

    assert response.status_code == 200, response.text
    assert response.json()["role"] == "staff"
    assert response.json()["staff_id"] == str(staff_id)


async def test_me_logs_out_a_user_disabled_after_their_token_was_issued(
    api: httpx2.AsyncClient,
    app_sessions: Sessions,
    owner_engine: AsyncEngine,
    integration_settings: Settings,
) -> None:
    tenant = await seed_tenant(app_sessions)
    headers = auth(integration_settings, tenant)
    async with owner_engine.begin() as conn:
        await conn.execute(
            text("UPDATE users SET is_active = false WHERE id = :id"), {"id": tenant.user_id}
        )

    response = await api.get(f"{API}/auth/me", headers=headers)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


async def test_me_rejects_a_token_for_a_user_that_does_not_exist(
    api: httpx2.AsyncClient, app_sessions: Sessions, integration_settings: Settings
) -> None:
    tenant = await seed_tenant(app_sessions)
    principal = Principal(uuid.uuid4(), tenant.tenant_id, Role.OWNER)
    headers = {"Authorization": f"Bearer {create_access_token(principal, integration_settings)}"}

    response = await api.get(f"{API}/auth/me", headers=headers)

    assert response.status_code == 401


async def test_me_needs_a_token(api: httpx2.AsyncClient) -> None:
    response = await api.get(f"{API}/auth/me")

    assert response.status_code == 401


# --- The overview -------------------------------------------------------------------


@dataclass(frozen=True)
class Clinic:
    tenant: SeededTenant
    owner: Headers
    other_owner: Headers


async def _call(
    sessions: Sessions,
    tenant: SeededTenant,
    started: datetime,
    seconds: int | None = None,
) -> uuid.UUID:
    """A call at a chosen time. With `seconds`, it has ended; otherwise it's still going."""
    ended = None if seconds is None else started + timedelta(seconds=seconds)
    status = CallStatus.IN_PROGRESS if seconds is None else CallStatus.COMPLETED
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        call_id = await session.scalar(
            text(
                "INSERT INTO calls (tenant_id, channel, status, started_at, ended_at) "
                "VALUES (:tenant_id, 'webrtc', :status, :started, :ended) RETURNING id"
            ),
            {
                "tenant_id": tenant.tenant_id,
                "status": status.value,
                "started": started,
                "ended": ended,
            },
        )
    assert isinstance(call_id, uuid.UUID)
    return call_id


async def _log(
    sessions: Sessions,
    tenant: SeededTenant,
    call_id: uuid.UUID,
    event_type: CallEventType,
    payload: dict[str, object] | None = None,
    latency_ms: int | None = None,
) -> None:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        await CallService(session, tenant.tenant_id).record_event(
            call_id, event_type, payload, latency_ms
        )


async def _tool(
    sessions: Sessions,
    tenant: SeededTenant,
    call_id: uuid.UUID,
    tool: str,
    result: dict[str, object],
    latency_ms: int,
) -> None:
    payload: dict[str, object] = {"tool": tool, "result": result}
    await _log(sessions, tenant, call_id, CallEventType.TOOL_RESULT, payload, latency_ms)


async def _turn(
    sessions: Sessions,
    tenant: SeededTenant,
    call_id: uuid.UUID,
    total_ms: int | None,
    stt_ms: int,
    agent_ms: int,
    first_audio_ms: int | None,
) -> None:
    metrics: dict[str, object] = {
        "stt_ms": stt_ms,
        "agent_ms": agent_ms,
        "tts_first_audio_ms": first_audio_ms,
    }
    await _log(sessions, tenant, call_id, CallEventType.VOICE_TURN, metrics, total_ms)


async def _hand_off(
    sessions: Sessions, tenant: SeededTenant, call_id: uuid.UUID, reason: HandoffReason
) -> None:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        await HandoffService(session, tenant.tenant_id).create_handoff(call_id, reason)


BOOKED = {"ok": True, "booking": "a1b2c3", "status": "confirmed"}
CHECKUP_WITH_RAO = {"service": "Checkup", "staff": "Dr. Rao"}


async def _set_timezone(sessions: Sessions, tenant: SeededTenant, zone: str) -> None:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        await session.execute(
            text("UPDATE tenants SET timezone = :zone WHERE id = :id"),
            {"zone": zone, "id": tenant.tenant_id},
        )


@pytest.fixture(scope="module")
async def clinic(app_sessions: Sessions, integration_settings: Settings) -> Clinic:
    """Three calls in the first three days of March in Kolkata, and some just outside."""
    s = app_sessions
    tenant, other = await seed_tenant(s), await seed_tenant(s)
    await _set_timezone(s, tenant, "Asia/Kolkata")

    # Midnight on March 1st, the very start of the window, and still February in UTC.
    # A new booking, four spoken turns (one never reached audio), one interruption.
    a = await _call(s, tenant, _local(1, 0), seconds=120)
    await _tool(s, tenant, a, "confirm_booking", {**BOOKED, **CHECKUP_WITH_RAO}, 40)
    await _turn(s, tenant, a, 1000, stt_ms=100, agent_ms=500, first_audio_ms=50)
    await _turn(s, tenant, a, 2000, stt_ms=200, agent_ms=600, first_audio_ms=60)
    await _turn(s, tenant, a, 3000, stt_ms=300, agent_ms=700, first_audio_ms=70)
    await _turn(s, tenant, a, None, stt_ms=400, agent_ms=800, first_audio_ms=None)
    await _log(s, tenant, a, CallEventType.BARGE_IN, {"heard": "Your booking is"})

    # 1 AM on March 2nd in Kolkata is still March 1st in UTC.
    b = await _call(s, tenant, _local(2, 1), seconds=60)
    await _tool(s, tenant, b, "confirm_booking", {**BOOKED, "moved": True}, 50)
    await _tool(s, tenant, b, "confirm_booking", {**BOOKED, "already_booked": True}, 60)
    await _hand_off(s, tenant, b, HandoffReason.MEDICAL)

    # March 3rd: a cancellation, a failed confirmation, a repeat of the cancellation.
    c = await _call(s, tenant, _local(3, 12))
    await _tool(s, tenant, c, "cancel_booking", {**BOOKED, "cancelled": True}, 70)
    failed = {"ok": False, "error": {"code": "nothing_held", "message": "No time is held."}}
    await _tool(s, tenant, c, "confirm_booking", failed, 80)
    repeat = {"ok": True, "status": "cancelled", "already_cancelled": True}
    await _tool(s, tenant, c, "confirm_booking", repeat, 120)
    await _hand_off(s, tenant, c, HandoffReason.CALLER_REQUEST)

    # A minute before the window, and the very moment it ends: neither counts.
    for started in (_local(28, 23, 59, month=2), _local(4, 0)):
        outside = await _call(s, tenant, started, seconds=30)
        await _tool(s, tenant, outside, "confirm_booking", BOOKED, 999)
        await _log(s, tenant, outside, CallEventType.BARGE_IN)
        await _hand_off(s, tenant, outside, HandoffReason.URGENT)

    # Another business, same days.
    elsewhere = await _call(s, other, _local(2, 12), seconds=45)
    await _tool(s, other, elsewhere, "confirm_booking", BOOKED, 999)
    await _log(s, other, elsewhere, CallEventType.BARGE_IN)
    await _hand_off(s, other, elsewhere, HandoffReason.URGENT)

    return Clinic(
        tenant=tenant,
        owner=auth(integration_settings, tenant),
        other_owner=auth(integration_settings, other),
    )


MARCH_1_TO_3 = {"start": _local(1, 0).isoformat(), "end": _local(4, 0).isoformat()}


async def _summary(
    api: httpx2.AsyncClient, headers: Headers, params: dict[str, str]
) -> dict[str, object]:
    response = await api.get(SUMMARY, params=params, headers=headers)
    assert response.status_code == 200, response.text
    body: dict[str, object] = response.json()
    return body


async def test_summary_counts_what_happened_on_the_calls(
    api: httpx2.AsyncClient, clinic: Clinic
) -> None:
    summary = await _summary(api, clinic.owner, MARCH_1_TO_3)

    assert summary["timezone"] == "Asia/Kolkata"
    assert summary["calls"] == 3
    assert summary["completed_calls"] == 2
    assert summary["average_call_seconds"] == 90.0  # only finished calls have a length
    assert summary["handed_off_calls"] == 2
    assert summary["handoff_rate"] == pytest.approx(2 / 3)
    assert summary["handoffs_by_reason"] == {"medical": 1, "caller_request": 1}
    assert summary["booked_by_agent"] == 1  # not the move, the cancellation, or the repeats
    assert summary["moved_by_agent"] == 1
    assert summary["cancelled_by_agent"] == 1
    assert summary["interruptions"] == 1


async def test_summary_reports_how_fast_replies_were(
    api: httpx2.AsyncClient, clinic: Clinic
) -> None:
    summary = await _summary(api, clinic.owner, MARCH_1_TO_3)

    assert summary["voice_latency"] == {
        "total": {"count": 3, "median_ms": 2000, "p95_ms": 2900},
        "speech_to_text_median_ms": 250,  # the unspoken turn was still transcribed
        "agent_median_ms": 650,
        "first_audio_median_ms": 60,
    }
    assert summary["tool_latency"] == {"count": 6, "median_ms": 65, "p95_ms": 110}


async def test_summary_counts_days_on_the_clinics_own_calendar(
    api: httpx2.AsyncClient, clinic: Clinic
) -> None:
    summary = await _summary(api, clinic.owner, MARCH_1_TO_3)

    assert summary["by_day"] == [
        {"day": "2026-03-01", "calls": 1, "handed_off": 0, "booked": 1},
        {"day": "2026-03-02", "calls": 1, "handed_off": 1, "booked": 0},
        {"day": "2026-03-03", "calls": 1, "handed_off": 1, "booked": 0},
    ]


async def test_summary_is_the_same_whatever_offset_the_window_is_written_in(
    api: httpx2.AsyncClient, clinic: Clinic
) -> None:
    in_utc = {
        "start": _local(1, 0).astimezone(ZoneInfo("UTC")).isoformat(),
        "end": _local(4, 0).astimezone(ZoneInfo("UTC")).isoformat(),
    }

    local = await _summary(api, clinic.owner, MARCH_1_TO_3)
    utc = await _summary(api, clinic.owner, in_utc)

    for key in ("start", "end"):
        local.pop(key)
        utc.pop(key)
    assert utc == local


async def test_summary_fills_quiet_days_with_zeros(api: httpx2.AsyncClient, clinic: Clinic) -> None:
    quiet = {"start": _local(1, 0, month=1).isoformat(), "end": _local(8, 0, month=1).isoformat()}

    summary = await _summary(api, clinic.owner, quiet)

    assert summary["calls"] == 0
    assert summary["average_call_seconds"] is None
    assert summary["handoff_rate"] is None
    assert summary["handoffs_by_reason"] == {}
    assert summary["voice_latency"] == {
        "total": {"count": 0, "median_ms": None, "p95_ms": None},
        "speech_to_text_median_ms": None,
        "agent_median_ms": None,
        "first_audio_median_ms": None,
    }
    days = summary["by_day"]
    assert isinstance(days, list)
    assert [day["day"] for day in days] == [f"2026-01-0{n}" for n in range(1, 8)]
    assert all(day["calls"] == day["handed_off"] == day["booked"] == 0 for day in days)
    assert summary["by_hour"] == [{"hour": hour, "calls": 0} for hour in range(24)]
    assert summary["booked_by_service"] == summary["booked_by_staff"] == []


async def test_summary_counts_calls_by_the_hour_on_the_clinics_clock(
    api: httpx2.AsyncClient, clinic: Clinic
) -> None:
    summary = await _summary(api, clinic.owner, MARCH_1_TO_3)

    hours = summary["by_hour"]
    assert isinstance(hours, list)
    assert [hour["hour"] for hour in hours] == list(range(24))
    # Midnight, 1 AM and noon in Kolkata: 18:30, 19:30 and 06:30 in UTC.
    assert {hour["hour"]: hour["calls"] for hour in hours if hour["calls"]} == {0: 1, 1: 1, 12: 1}


async def test_summary_says_what_callers_booked(api: httpx2.AsyncClient, clinic: Clinic) -> None:
    summary = await _summary(api, clinic.owner, MARCH_1_TO_3)

    # Only the new booking: not the move, the repeat, or the calls outside the window.
    assert summary["booked_by_service"] == [{"name": "Checkup", "count": 1}]
    assert summary["booked_by_staff"] == [{"name": "Dr. Rao", "count": 1}]


async def test_what_callers_booked_comes_most_booked_first(
    app_sessions: Sessions, api: httpx2.AsyncClient, integration_settings: Settings
) -> None:
    s = app_sessions
    tenant = await seed_tenant(s)
    call = await _call(s, tenant, datetime(2026, 3, 10, 9, tzinfo=ZoneInfo("UTC")), seconds=300)
    consultation = {"service": "Consultation"}
    for result in (
        {**BOOKED, **CHECKUP_WITH_RAO},
        {**BOOKED, **consultation, "staff": "Dr. Mehta"},
        {**BOOKED, **consultation, "staff": "Dr. Rao"},
        BOOKED,  # logged before the names were kept
        {**BOOKED, **consultation, "staff": "Dr. Mehta", "moved": True},
    ):
        await _tool(s, tenant, call, "confirm_booking", result, 40)

    window = {"start": "2026-03-10T00:00:00Z", "end": "2026-03-11T00:00:00Z"}
    summary = await _summary(api, auth(integration_settings, tenant), window)

    assert summary["booked_by_service"] == [
        {"name": "Consultation", "count": 2},
        {"name": "Checkup", "count": 1},
        {"name": None, "count": 1},
    ]
    assert summary["booked_by_staff"] == [
        {"name": "Dr. Rao", "count": 2},
        {"name": "Dr. Mehta", "count": 1},
        {"name": None, "count": 1},
    ]


async def test_summary_only_sees_its_own_business(api: httpx2.AsyncClient, clinic: Clinic) -> None:
    summary = await _summary(api, clinic.other_owner, MARCH_1_TO_3)

    assert summary["timezone"] == "UTC"
    assert summary["calls"] == 1
    assert summary["booked_by_agent"] == 1
    assert summary["interruptions"] == 1
    assert summary["handoffs_by_reason"] == {"urgent": 1}


@pytest.mark.parametrize(
    "span", [timedelta(0), timedelta(hours=-1), timedelta(days=93)], ids=["empty", "back", "long"]
)
async def test_summary_rejects_bad_windows(
    span: timedelta, api: httpx2.AsyncClient, clinic: Clinic
) -> None:
    start = _local(1, 0)

    response = await api.get(
        SUMMARY,
        params={"start": start.isoformat(), "end": (start + span).isoformat()},
        headers=clinic.owner,
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


async def test_summary_allows_a_whole_quarter(api: httpx2.AsyncClient, clinic: Clinic) -> None:
    start = _local(1, 0)
    params = {"start": start.isoformat(), "end": (start + timedelta(days=92)).isoformat()}

    summary = await _summary(api, clinic.owner, params)

    by_day = summary["by_day"]
    assert isinstance(by_day, list)
    assert len(by_day) == 92


async def test_summary_needs_a_time_zone_on_the_window(
    api: httpx2.AsyncClient, clinic: Clinic
) -> None:
    response = await api.get(
        SUMMARY,
        params={"start": "2026-03-01T00:00:00", "end": "2026-03-04T00:00:00"},
        headers=clinic.owner,
    )

    assert response.status_code == 422
