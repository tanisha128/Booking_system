"""Calls, the replayable event log, and the handoff queue."""

import asyncio
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from sqlalchemy import func, select

from receptionist.core.config import Settings
from receptionist.core.db import tenant_transaction
from receptionist.core.errors import NotFoundError
from receptionist.core.security import Principal, Role, create_access_token
from receptionist.modules.calls.models import (
    Call,
    CallChannel,
    CallEventType,
    CallStatus,
    HandoffReason,
)
from receptionist.modules.calls.schemas import CallRead, HandoffRead
from receptionist.modules.calls.service import CallService, HandoffService
from receptionist.modules.tenancy.service import provision_user
from tests.integration.api_helpers import Headers, auth
from tests.integration.factories import SeededTenant, Sessions, random_e164, seed_tenant

API = "/api/v1"


@dataclass(frozen=True)
class Scene:
    tenant: SeededTenant
    manager: Headers
    other_manager: Headers
    outsider: Headers


async def _manager_login(settings: Settings, sessions: Sessions, tenant: SeededTenant) -> Headers:
    user_id = await provision_user(
        sessions,
        tenant_id=tenant.tenant_id,
        email=f"manager-{uuid.uuid4().hex}@example.com",
        password="a-long-enough-password",
        role=Role.MANAGER,
    )
    token = create_access_token(Principal(user_id, tenant.tenant_id, Role.MANAGER), settings)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="module")
async def scene(integration_settings: Settings, app_sessions: Sessions) -> Scene:
    tenant = await seed_tenant(app_sessions)
    other = await seed_tenant(app_sessions)
    return Scene(
        tenant=tenant,
        manager=await _manager_login(integration_settings, app_sessions, tenant),
        other_manager=await _manager_login(integration_settings, app_sessions, tenant),
        outsider=auth(integration_settings, other, Role.MANAGER),
    )


async def _start(
    sessions: Sessions,
    tenant: SeededTenant,
    provider_call_id: str | None = None,
    caller_phone: str | None = None,
) -> CallRead:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        return await CallService(session, tenant.tenant_id).start_call(
            channel=CallChannel.PSTN,
            caller_phone=caller_phone,
            provider_call_id=provider_call_id,
        )


async def _event(
    sessions: Sessions,
    tenant: SeededTenant,
    call_id: uuid.UUID,
    event_type: CallEventType = CallEventType.CALLER_TURN,
    payload: dict[str, object] | None = None,
    latency_ms: int | None = None,
) -> int:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        event = await CallService(session, tenant.tenant_id).record_event(
            call_id, event_type, payload, latency_ms
        )
    return event.seq


async def _end(sessions: Sessions, tenant: SeededTenant, call_id: uuid.UUID) -> CallRead:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        return await CallService(session, tenant.tenant_id).end_call(call_id)


async def _handoff(sessions: Sessions, tenant: SeededTenant, call_id: uuid.UUID) -> HandoffRead:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        return await HandoffService(session, tenant.tenant_id).create_handoff(
            call_id, HandoffReason.MEDICAL, "Chest pain mentioned"
        )


async def _events(
    api: httpx2.AsyncClient, scene: Scene, call_id: uuid.UUID
) -> list[dict[str, object]]:
    response = await api.get(f"{API}/calls/{call_id}/events", headers=scene.manager)
    assert response.status_code == 200, response.text
    events: list[dict[str, object]] = response.json()
    return events


# --- Starting and ending ------------------------------------------------------------


async def test_a_new_call_logs_its_start_and_finds_the_caller(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    call = await _start(app_sessions, scene.tenant, caller_phone=random_e164())

    events = await _events(api, scene, call.id)

    assert call.status is CallStatus.IN_PROGRESS
    assert call.customer_id is not None
    assert [e["type"] for e in events] == ["call_started"]
    assert events[0]["seq"] == 0


@pytest.mark.parametrize("caller_phone", [None, "anonymous", "555-1234"])
async def test_a_call_without_a_usable_number_still_goes_ahead(
    caller_phone: str | None, app_sessions: Sessions, scene: Scene
) -> None:
    call = await _start(app_sessions, scene.tenant, caller_phone=caller_phone)

    assert call.customer_id is None
    assert call.caller_phone == caller_phone


async def test_a_retried_webhook_does_not_start_a_second_call(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    provider_id = f"CA{uuid.uuid4().hex}"

    first = await _start(app_sessions, scene.tenant, provider_id)
    retry = await _start(app_sessions, scene.tenant, provider_id)

    assert first.id == retry.id
    assert len(await _events(api, scene, first.id)) == 1


async def test_simultaneous_webhooks_start_one_call(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    provider_id = f"CA{uuid.uuid4().hex}"

    calls = await asyncio.gather(
        *(_start(app_sessions, scene.tenant, provider_id) for _ in range(10))
    )

    assert len({call.id for call in calls}) == 1
    assert len(await _events(api, scene, calls[0].id)) == 1
    async with tenant_transaction(app_sessions, scene.tenant.tenant_id) as session:
        count = await session.scalar(
            select(func.count()).select_from(Call).where(Call.provider_call_id == provider_id)
        )
    assert count == 1


async def test_the_same_provider_id_in_another_tenant_is_a_different_call(
    app_sessions: Sessions, scene: Scene
) -> None:
    provider_id = f"CA{uuid.uuid4().hex}"
    other = await seed_tenant(app_sessions)

    ours = await _start(app_sessions, scene.tenant, provider_id)
    theirs = await _start(app_sessions, other, provider_id)

    assert ours.id != theirs.id


async def test_ending_a_call_records_it_once(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    call = await _start(app_sessions, scene.tenant)

    ended = await _end(app_sessions, scene.tenant, call.id)
    again = await _end(app_sessions, scene.tenant, call.id)

    assert ended.status is CallStatus.COMPLETED
    assert ended.ended_at is not None
    assert again.ended_at == ended.ended_at
    assert [e["type"] for e in await _events(api, scene, call.id)] == [
        "call_started",
        "call_ended",
    ]


async def test_a_call_can_be_started_and_ended_in_one_transaction(
    app_sessions: Sessions, scene: Scene
) -> None:
    """ended_at must not land before started_at, however the clocks compare."""
    async with tenant_transaction(app_sessions, scene.tenant.tenant_id) as session:
        service = CallService(session, scene.tenant.tenant_id)
        call = await service.start_call(channel=CallChannel.WEBRTC)
        ended = await service.end_call(call.id)

    assert ended.ended_at is not None


# --- Requirement 4: a call can be replayed ------------------------------------------


async def test_every_turn_tool_call_and_latency_can_be_replayed_in_order(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    call = await _start(app_sessions, scene.tenant)
    script: list[tuple[CallEventType, dict[str, object], int | None]] = [
        (CallEventType.CALLER_TURN, {"text": "Can I book for Monday?"}, 240),
        (CallEventType.TOOL_CALL, {"tool": "check_availability", "args": {"day": "Mon"}}, None),
        (CallEventType.TOOL_RESULT, {"tool": "check_availability", "slots": 3}, 18),
        (CallEventType.AGENT_TURN, {"text": "I have 10am free."}, 610),
    ]
    for event_type, payload, latency_ms in script:
        await _event(app_sessions, scene.tenant, call.id, event_type, payload, latency_ms)
    await _end(app_sessions, scene.tenant, call.id)

    events = await _events(api, scene, call.id)

    assert [e["seq"] for e in events] == list(range(6))
    assert [e["type"] for e in events[1:5]] == [s[0].value for s in script]
    assert [e["payload"] for e in events[1:5]] == [s[1] for s in script]
    assert [e["latency_ms"] for e in events[1:5]] == [s[2] for s in script]


async def test_simultaneous_events_get_unique_gapless_positions(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    call = await _start(app_sessions, scene.tenant)

    seqs = await asyncio.gather(*(_event(app_sessions, scene.tenant, call.id) for _ in range(20)))

    assert sorted(seqs) == list(range(1, 21))
    assert [e["seq"] for e in await _events(api, scene, call.id)] == list(range(21))


async def test_a_rejected_action_can_still_be_logged(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    """The action's transaction rolls back; its event is written in a separate one."""
    call = await _start(app_sessions, scene.tenant)

    async def failing_tool_call() -> None:
        async with tenant_transaction(app_sessions, scene.tenant.tenant_id) as session:
            await CallService(session, scene.tenant.tenant_id).record_event(
                call.id, CallEventType.TOOL_CALL, {"tool": "confirm_booking"}
            )
            raise NotFoundError("simulated tool failure")

    with pytest.raises(NotFoundError):
        await failing_tool_call()

    await _event(app_sessions, scene.tenant, call.id, CallEventType.ERROR, {"code": "slot_taken"})

    events = await _events(api, scene, call.id)
    assert [e["type"] for e in events] == ["call_started", "error"]
    assert [e["seq"] for e in events] == [0, 1]  # rolled-back positions leave no gap


async def test_event_for_an_unknown_call_is_not_found(app_sessions: Sessions, scene: Scene) -> None:
    with pytest.raises(NotFoundError):
        await _event(app_sessions, scene.tenant, uuid.uuid4())


# --- Reading calls ------------------------------------------------------------------


async def test_list_shows_recent_calls_newest_first(
    api: httpx2.AsyncClient,
    integration_settings: Settings,
    app_sessions: Sessions,
    scene: Scene,
) -> None:
    other = await seed_tenant(app_sessions)
    first = await _start(app_sessions, other)
    second = await _start(app_sessions, other)
    now = datetime.now(UTC)
    params = {
        "start": (now - timedelta(minutes=5)).isoformat(),
        "end": (now + timedelta(minutes=5)).isoformat(),
    }

    theirs = await api.get(
        f"{API}/calls", params=params, headers=auth(integration_settings, other, Role.MANAGER)
    )
    ours = await api.get(f"{API}/calls", params=params, headers=scene.manager)

    assert [c["id"] for c in theirs.json()][:2] == [str(second.id), str(first.id)]
    assert str(first.id) not in {c["id"] for c in ours.json()}


@pytest.mark.parametrize(
    "span", [timedelta(hours=-1), timedelta(days=63)], ids=["backwards", "too-long"]
)
async def test_list_rejects_bad_windows(
    span: timedelta, api: httpx2.AsyncClient, scene: Scene
) -> None:
    now = datetime.now(UTC)

    response = await api.get(
        f"{API}/calls",
        params={"start": now.isoformat(), "end": (now + span).isoformat()},
        headers=scene.manager,
    )

    assert response.status_code == 422


async def test_another_tenants_call_is_not_found(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    call = await _start(app_sessions, scene.tenant)

    detail = await api.get(f"{API}/calls/{call.id}", headers=scene.outsider)
    events = await api.get(f"{API}/calls/{call.id}/events", headers=scene.outsider)

    assert detail.status_code == events.status_code == 404


# --- Handoffs -----------------------------------------------------------------------


async def test_a_handoff_is_logged_on_the_call_and_joins_the_queue(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    call = await _start(app_sessions, scene.tenant)

    handoff = await _handoff(app_sessions, scene.tenant, call.id)

    events = await _events(api, scene, call.id)
    assert events[-1]["type"] == "handoff"
    assert events[-1]["payload"] == {"handoff_id": str(handoff.id), "reason": "medical"}
    queue = await api.get(f"{API}/handoffs", params={"status": "open"}, headers=scene.manager)
    assert str(handoff.id) in {h["id"] for h in queue.json()}


async def test_a_retried_handoff_does_not_open_a_second(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    call = await _start(app_sessions, scene.tenant)

    handoffs = await asyncio.gather(
        *(_handoff(app_sessions, scene.tenant, call.id) for _ in range(10))
    )

    assert len({h.id for h in handoffs}) == 1
    types = [e["type"] for e in await _events(api, scene, call.id)]
    assert types.count("handoff") == 1


async def test_handoff_for_an_unknown_call_is_not_found(
    app_sessions: Sessions, scene: Scene
) -> None:
    with pytest.raises(NotFoundError):
        await _handoff(app_sessions, scene.tenant, uuid.uuid4())


async def test_claim_then_resolve(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    call = await _start(app_sessions, scene.tenant)
    handoff = await _handoff(app_sessions, scene.tenant, call.id)

    claimed = await api.post(f"{API}/handoffs/{handoff.id}/claim", headers=scene.manager)
    resolved = await api.post(
        f"{API}/handoffs/{handoff.id}/resolve",
        json={"notes": "Called back, advised to see a doctor"},
        headers=scene.manager,
    )

    assert claimed.json()["status"] == "claimed"
    assert claimed.json()["assigned_user_id"] is not None
    assert resolved.json()["status"] == "resolved"
    assert resolved.json()["resolved_at"] is not None
    assert resolved.json()["assigned_user_id"] == claimed.json()["assigned_user_id"]
    assert resolved.json()["notes"] == "Called back, advised to see a doctor"


async def test_someone_elses_claim_is_refused_but_your_own_is_repeatable(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    call = await _start(app_sessions, scene.tenant)
    handoff = await _handoff(app_sessions, scene.tenant, call.id)
    url = f"{API}/handoffs/{handoff.id}/claim"

    first = await api.post(url, headers=scene.manager)
    repeat = await api.post(url, headers=scene.manager)
    other = await api.post(url, headers=scene.other_manager)

    assert first.status_code == repeat.status_code == 200
    assert other.status_code == 409
    assert other.json()["error"]["code"] == "handoff_already_claimed"


async def test_simultaneous_claims_have_one_winner(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    call = await _start(app_sessions, scene.tenant)
    handoff = await _handoff(app_sessions, scene.tenant, call.id)
    url = f"{API}/handoffs/{handoff.id}/claim"

    responses = await asyncio.gather(
        api.post(url, headers=scene.manager), api.post(url, headers=scene.other_manager)
    )

    assert Counter(r.status_code for r in responses) == {200: 1, 409: 1}


async def test_a_second_claim_waits_for_the_first_to_finish(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    """Without the row lock, both would read "open" and both would think they won."""
    call = await _start(app_sessions, scene.tenant)
    handoff = await _handoff(app_sessions, scene.tenant, call.id)

    async with tenant_transaction(app_sessions, scene.tenant.tenant_id) as session:
        await HandoffService(session, scene.tenant.tenant_id).claim(
            handoff.id, scene.tenant.user_id
        )
        second = asyncio.create_task(
            api.post(f"{API}/handoffs/{handoff.id}/claim", headers=scene.other_manager)
        )
        await asyncio.sleep(0.3)
        waited = not second.done()

    response = await second
    assert waited
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "handoff_already_claimed"


async def test_a_resolved_handoff_is_closed_but_the_call_can_escalate_again(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    call = await _start(app_sessions, scene.tenant)
    first = await _handoff(app_sessions, scene.tenant, call.id)
    await api.post(f"{API}/handoffs/{first.id}/resolve", json={}, headers=scene.manager)

    claim = await api.post(f"{API}/handoffs/{first.id}/claim", headers=scene.manager)
    resolve = await api.post(f"{API}/handoffs/{first.id}/resolve", json={}, headers=scene.manager)
    second = await _handoff(app_sessions, scene.tenant, call.id)

    assert claim.json()["error"]["code"] == resolve.json()["error"]["code"] == "handoff_closed"
    assert second.id != first.id


async def test_queue_is_oldest_first_and_resolved_ones_leave_it(
    api: httpx2.AsyncClient, integration_settings: Settings, app_sessions: Sessions
) -> None:
    tenant = await seed_tenant(app_sessions)
    headers = auth(integration_settings, tenant, Role.MANAGER)
    older = await _handoff(app_sessions, tenant, (await _start(app_sessions, tenant)).id)
    newer = await _handoff(app_sessions, tenant, (await _start(app_sessions, tenant)).id)
    done = await _handoff(app_sessions, tenant, (await _start(app_sessions, tenant)).id)
    await api.post(f"{API}/handoffs/{done.id}/resolve", json={}, headers=headers)

    queue = await api.get(f"{API}/handoffs", params={"status": "open"}, headers=headers)

    mine = {str(older.id), str(newer.id), str(done.id)}  # seeding opens one of its own
    assert [h["id"] for h in queue.json() if h["id"] in mine] == [str(older.id), str(newer.id)]


async def test_another_tenants_handoff_cannot_be_seen_or_touched(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    call = await _start(app_sessions, scene.tenant)
    handoff = await _handoff(app_sessions, scene.tenant, call.id)

    queue = await api.get(f"{API}/handoffs", headers=scene.outsider)
    claim = await api.post(f"{API}/handoffs/{handoff.id}/claim", headers=scene.outsider)
    resolve = await api.post(
        f"{API}/handoffs/{handoff.id}/resolve", json={}, headers=scene.outsider
    )

    assert str(handoff.id) not in {h["id"] for h in queue.json()}
    assert claim.status_code == resolve.status_code == 404


async def test_list_says_who_rang_and_what_came_of_it(
    api: httpx2.AsyncClient, app_sessions: Sessions, scene: Scene
) -> None:
    """The calls list shows a name and an outcome, not just a phone number."""
    booked = await _start(app_sessions, scene.tenant, caller_phone=random_e164())
    for result in (
        {"ok": True, "status": "confirmed"},
        {"ok": True, "already_booked": True},
        {"ok": True, "moved": True},
    ):
        await _event(
            app_sessions,
            scene.tenant,
            booked.id,
            CallEventType.TOOL_RESULT,
            {
                "tool": "confirm_booking" if "moved" not in result else "reschedule",
                "result": result,
            },
        )
    handed = await _start(app_sessions, scene.tenant)
    async with tenant_transaction(app_sessions, scene.tenant.tenant_id) as session:
        await HandoffService(session, scene.tenant.tenant_id).create_handoff(
            handed.id, HandoffReason.CALLER_REQUEST
        )
    now = datetime.now(UTC)
    params = {
        "start": (now - timedelta(minutes=5)).isoformat(),
        "end": (now + timedelta(minutes=5)).isoformat(),
    }

    response = await api.get(f"{API}/calls", params=params, headers=scene.manager)

    listed = {c["id"]: c for c in response.json()}
    first, second = listed[str(booked.id)], listed[str(handed.id)]
    assert (first["booked"], first["moved"], first["cancelled"], first["handed_off"]) == (
        1,
        1,
        0,
        False,
    )
    assert "caller_name" in first
    assert (second["booked"], second["handed_off"], second["caller_name"]) == (0, True, None)
