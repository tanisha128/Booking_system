"""Voice calls through the real WebSocket route and a real database, with fake speech."""

import json
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient, WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from receptionist.core.config import Environment, Settings
from receptionist.core.security import Role
from receptionist.integrations.llm.fake import ScriptedLLM, say, tool_call
from receptionist.integrations.stt.base import FRAME_BYTES, FRAME_MS
from receptionist.integrations.stt.fake import LoudnessVAD, ScriptedSTT, loud_frame, quiet_frame
from receptionist.integrations.tts.fake import FakeTTS
from receptionist.main import create_app
from receptionist.modules.calls.models import HandoffReason
from receptionist.modules.telephony.providers import VoiceProviders
from receptionist.modules.telephony.router import (
    CLOSE_BAD_REQUEST,
    CLOSE_BUSY,
    CLOSE_FORBIDDEN,
    CLOSE_TOO_LARGE,
    CLOSE_UNAUTHENTICATED,
    CLOSE_VOICE_OFF,
    MAX_AUDIO_MESSAGE_BYTES,
)
from receptionist.modules.telephony.session import VoiceLimits
from tests.integration.api_helpers import auth, next_monday_at
from tests.integration.factories import (
    SeededTenant,
    Sessions,
    add_bookable_staff,
    only_offered_by_new_staff,
    seed_tenant,
)

pytestmark = pytest.mark.integration

URL = "/api/v1/voice/calls"
PHONE = "+15550107788"
TEN_AM = next_monday_at(10)
TEN_LOCAL = TEN_AM.strftime("%Y-%m-%dT%H:%M")
SPEECH = loud_frame() * (VoiceLimits().barge_in_ms // FRAME_MS + 8)
PAUSE = quiet_frame() * (VoiceLimits().end_silence_ms // FRAME_MS + 2)


@dataclass
class VoiceApp:
    client: TestClient
    app: FastAPI
    settings: Settings

    def script(self, llm: list[Any], stt: list[Any]) -> None:
        self.app.state.llm = ScriptedLLM(llm)
        self.app.state.voice = VoiceProviders(
            stt=ScriptedSTT(stt), tts=FakeTTS(), new_vad=LoudnessVAD
        )

    def token(self, tenant: SeededTenant, role: Role = Role.OWNER) -> str:
        staff_id = tenant.staff_id if role is Role.STAFF else None
        header = auth(self.settings, tenant, role, staff_id)
        return header["Authorization"].removeprefix("Bearer ")

    def headers(self, tenant: SeededTenant) -> dict[str, str]:
        return auth(self.settings, tenant)


@pytest.fixture
async def tenant(app_sessions: Sessions) -> SeededTenant:
    seeded = await seed_tenant(app_sessions)
    await add_bookable_staff(app_sessions, seeded)
    await only_offered_by_new_staff(app_sessions, seeded)
    return seeded


@pytest.fixture
def voice_app(integration_settings: Settings, migrated: None) -> Iterator[VoiceApp]:
    app = create_app(integration_settings)
    with TestClient(app) as client:
        yield VoiceApp(client, app, integration_settings)


def _start(socket: WebSocketTestSession, token: str, **extra: Any) -> None:
    socket.send_text(json.dumps({"type": "start", "token": token, "caller_phone": PHONE} | extra))


def _until(socket: WebSocketTestSession, wanted: str) -> dict[str, Any]:
    """Read past audio and other messages until this type of message arrives."""
    for _ in range(2000):
        message = socket.receive()
        if message["type"] == "websocket.close":
            raise AssertionError(f"closed while waiting for {wanted}")
        text = message.get("text")
        if text is not None:
            parsed: dict[str, Any] = json.loads(text)
            if parsed["type"] == wanted:
                return parsed
    raise AssertionError(f"never received {wanted}")


def _end(socket: WebSocketTestSession) -> None:
    """Hang up, and wait for the server to confirm that the call is closed."""
    socket.send_text(json.dumps({"type": "end"}))
    assert _until(socket, "call_ended")["reason"] == "caller_ended"
    assert socket.receive()["type"] == "websocket.close"


def _read_until_closed(socket: WebSocketTestSession) -> None:
    for _ in range(2000):
        _receive_any(socket)


def _receive_any(socket: WebSocketTestSession) -> None:
    message = socket.receive()
    if message["type"] == "websocket.close":
        raise WebSocketDisconnect(message.get("code", 1000), message.get("reason"))


def _send_audio(socket: WebSocketTestSession, audio: bytes) -> None:
    """In small pieces, like the real page. A single large message would be refused."""
    for start in range(0, len(audio), FRAME_BYTES):
        socket.send_bytes(audio[start : start + FRAME_BYTES])


def _speak(socket: WebSocketTestSession) -> None:
    _send_audio(socket, SPEECH)
    _send_audio(socket, PAUSE)


def _refused_with(voice_app: VoiceApp, send: Any) -> int:
    with voice_app.client.websocket_connect(URL) as socket:
        send(socket)
        with pytest.raises(WebSocketDisconnect) as refused:
            socket.receive_text()
    return refused.value.code


def _events(voice_app: VoiceApp, tenant: SeededTenant, call_id: str) -> list[dict[str, Any]]:
    response = voice_app.client.get(
        f"/api/v1/calls/{call_id}/events", headers=voice_app.headers(tenant)
    )
    assert response.status_code == 200, response.text
    events: list[dict[str, Any]] = response.json()
    return events


def _bookings(voice_app: VoiceApp, tenant: SeededTenant) -> list[dict[str, Any]]:
    response = voice_app.client.get(
        "/api/v1/bookings",
        headers=voice_app.headers(tenant),
        params={
            "start": (TEN_AM - timedelta(hours=1)).isoformat(),
            "end": (TEN_AM + timedelta(hours=1)).isoformat(),
        },
    )
    assert response.status_code == 200, response.text
    bookings: list[dict[str, Any]] = response.json()
    return bookings


# --- A whole spoken call ------------------------------------------------------------


def test_a_spoken_call_books_an_appointment(voice_app: VoiceApp, tenant: SeededTenant) -> None:
    voice_app.script(
        [
            tool_call("hold_slot", service="Consultation", start=TEN_LOCAL),
            tool_call("confirm_booking"),
        ],
        ["A consultation at ten please", "Tanisha"],
    )

    with voice_app.client.websocket_connect(URL) as socket:
        _start(socket, voice_app.token(tenant))
        ready = _until(socket, "ready")
        assert ready["sample_rate"] == FakeTTS().sample_rate
        greeting = _until(socket, "reply")
        assert "How can I help" in greeting["text"]
        _until(socket, "speech_done")

        _speak(socket)
        assert _until(socket, "transcript")["text"] == "A consultation at ten please"
        assert "What name shall I book it under?" in _until(socket, "reply")["text"]
        _until(socket, "metrics")
        assert _bookings(voice_app, tenant) == []

        _speak(socket)
        assert _until(socket, "reply")["text"].endswith(
            "is booked for Tanisha. Is there anything else I can help with?"
        )
        metrics = _until(socket, "metrics")
        assert metrics["total_ms"] >= VoiceLimits().end_silence_ms
        _end(socket)

    [booking] = _bookings(voice_app, tenant)
    assert booking["customer_name"] == "Tanisha"

    events = _events(voice_app, tenant, ready["call_id"])
    kinds = [event["type"] for event in events]
    assert kinds.count("caller_turn") == 2
    assert kinds.count("voice_turn") == 2
    assert kinds[-1] == "call_ended"
    assert {"tool_call", "tool_result", "agent_turn"} <= set(kinds)
    spoken = [event for event in events if event["type"] == "voice_turn"]
    assert all(event["latency_ms"] == event["payload"]["total_ms"] for event in spoken)


def test_without_live_captions_no_partial_transcripts_are_made(
    voice_app: VoiceApp, tenant: SeededTenant
) -> None:
    """Each caption is a request, so with a hosted service they are switched off."""
    voice_app.script([say("Okay.")], ["one", "two", "three"])
    voice_app.app.state.voice.live_captions = False
    long_speech = loud_frame() * (2_500 // FRAME_MS)

    with voice_app.client.websocket_connect(URL) as socket:
        _start(socket, voice_app.token(tenant))
        _until(socket, "speech_done")
        _send_audio(socket, long_speech + PAUSE)
        assert _until(socket, "transcript")["text"] == "one"
        _end(socket)

    stt: ScriptedSTT = voice_app.app.state.voice.stt
    assert len(stt.heard) == 1


def test_the_greeting_names_the_clinic_and_is_logged(
    voice_app: VoiceApp, tenant: SeededTenant
) -> None:
    voice_app.script([], [])
    name = voice_app.client.get("/api/v1/tenant", headers=voice_app.headers(tenant)).json()["name"]

    with voice_app.client.websocket_connect(URL) as socket:
        _start(socket, voice_app.token(tenant))
        call_id = _until(socket, "ready")["call_id"]
        greeting = _until(socket, "reply")
        _end(socket)

    assert name in greeting["text"]
    logged = [e for e in _events(voice_app, tenant, call_id) if e["type"] == "agent_turn"]
    assert logged[0]["payload"]["text"] == greeting["text"]


def test_an_urgent_call_goes_to_staff_and_then_ends(
    voice_app: VoiceApp, tenant: SeededTenant
) -> None:
    voice_app.script([], ["I have crushing chest pain right now"])

    with voice_app.client.websocket_connect(URL) as socket:
        _start(socket, voice_app.token(tenant))
        _until(socket, "speech_done")
        _speak(socket)
        reply = _until(socket, "reply")
        assert reply["handed_off"] is True
        assert "emergency" in reply["text"]
        assert _until(socket, "call_ended")["reason"] == "handed_off"

    handoffs = voice_app.client.get("/api/v1/handoffs", headers=voice_app.headers(tenant)).json()
    assert HandoffReason.URGENT.value in [handoff["reason"] for handoff in handoffs]


def test_after_an_interruption_the_model_knows_what_was_heard(
    voice_app: VoiceApp, tenant: SeededTenant
) -> None:
    long_reply = " ".join(["word"] * 30)
    voice_app.script([say(long_reply), say("Okay then.")], ["first", "second"])

    with voice_app.client.websocket_connect(URL) as socket:
        _start(socket, voice_app.token(tenant))
        call_id = _until(socket, "ready")["call_id"]
        _until(socket, "speech_done")

        _speak(socket)
        _until(socket, "reply")
        _send_audio(socket, SPEECH)
        _until(socket, "stop_audio")
        _send_audio(socket, PAUSE)
        assert _until(socket, "reply")["text"] == "Okay then."
        _end(socket)

    interrupted = [e for e in _events(voice_app, tenant, call_id) if e["type"] == "barge_in"]
    assert interrupted[0]["payload"]["reply"] == long_reply
    llm: ScriptedLLM = voice_app.app.state.llm
    notes = [m.content for m in llm.requests[-1] if m.role == "system"]
    assert any("your last reply" in note for note in notes)


# --- When a caller hangs up ---------------------------------------------------------


def _wait_until_closed(voice_app: VoiceApp, tenant: SeededTenant, call_id: str) -> str:
    status = ""
    for _ in range(100):
        call = voice_app.client.get(f"/api/v1/calls/{call_id}", headers=voice_app.headers(tenant))
        status = call.json()["status"]
        if status != "in_progress":
            break
        time.sleep(0.05)
    return status


def test_hanging_up_ends_the_call_and_frees_its_hold(
    voice_app: VoiceApp, tenant: SeededTenant
) -> None:
    voice_app.script(
        [tool_call("hold_slot", service="Consultation", start=TEN_LOCAL), say("Shall I?")],
        ["Ten please"],
    )

    with voice_app.client.websocket_connect(URL) as socket:
        _start(socket, voice_app.token(tenant))
        call_id = _until(socket, "ready")["call_id"]
        _until(socket, "speech_done")
        _speak(socket)
        _until(socket, "metrics")
        socket.close()  # the caller just goes away, with no goodbye
        assert _wait_until_closed(voice_app, tenant, call_id) == "completed"

    assert _events(voice_app, tenant, call_id)[-1]["type"] == "call_ended"
    assert _bookings(voice_app, tenant) == []
    assert voice_app.app.state.voice_calls == 0


# --- Who can connect ----------------------------------------------------------------


def test_a_bad_token_is_refused(voice_app: VoiceApp) -> None:
    voice_app.script([], [])

    code = _refused_with(voice_app, lambda socket: _start(socket, "not-a-token"))

    assert code == CLOSE_UNAUTHENTICATED


def test_staff_cannot_use_it(voice_app: VoiceApp, tenant: SeededTenant) -> None:
    voice_app.script([], [])

    code = _refused_with(
        voice_app, lambda socket: _start(socket, voice_app.token(tenant, Role.STAFF))
    )

    assert code == CLOSE_FORBIDDEN


@pytest.mark.parametrize("role", [Role.OWNER, Role.MANAGER])
def test_owners_and_managers_can(voice_app: VoiceApp, tenant: SeededTenant, role: Role) -> None:
    voice_app.script([], [])

    with voice_app.client.websocket_connect(URL) as socket:
        _start(socket, voice_app.token(tenant, role))
        _until(socket, "ready")
        _end(socket)


@pytest.mark.parametrize(
    "first_message",
    [
        "not json",
        json.dumps({"type": "something"}),
        json.dumps({"type": "start"}),
        json.dumps({"type": "start", "token": "x", "tenant_id": str(uuid.uuid4())}),
    ],
    ids=["not-json", "wrong-type", "no-token", "names-a-tenant"],
)
def test_a_bad_first_message_is_refused(voice_app: VoiceApp, first_message: str) -> None:
    voice_app.script([], [])

    code = _refused_with(voice_app, lambda socket: socket.send_text(first_message))

    assert code == CLOSE_BAD_REQUEST


@pytest.mark.parametrize(
    "phone", ["9876543210", "", None], ids=["no-country-code", "empty", "missing"]
)
def test_a_number_that_cannot_book_is_refused_before_the_call(
    voice_app: VoiceApp, tenant: SeededTenant, phone: str | None
) -> None:
    voice_app.script([], [])

    with voice_app.client.websocket_connect(URL) as socket:
        socket.send_text(
            json.dumps({"type": "start", "token": voice_app.token(tenant), "caller_phone": phone})
        )
        with pytest.raises(WebSocketDisconnect) as refused:
            socket.receive_text()

    assert refused.value.code == CLOSE_BAD_REQUEST
    assert "country code" in (refused.value.reason or "")


def test_a_number_with_spaces_is_stored_properly(voice_app: VoiceApp, tenant: SeededTenant) -> None:
    voice_app.script([], [])

    with voice_app.client.websocket_connect(URL) as socket:
        _start(socket, voice_app.token(tenant), caller_phone="+91 98765 43210")
        call_id = _until(socket, "ready")["call_id"]
        _end(socket)

    call = voice_app.client.get(f"/api/v1/calls/{call_id}", headers=voice_app.headers(tenant))
    assert call.json()["caller_phone"] == "+919876543210"
    assert call.json()["customer_id"] is not None


def test_audio_before_logging_in_is_refused(voice_app: VoiceApp) -> None:
    voice_app.script([], [])

    code = _refused_with(voice_app, lambda socket: socket.send_bytes(SPEECH))

    assert code == CLOSE_BAD_REQUEST


def test_a_call_belongs_to_the_clinic_in_the_token(
    voice_app: VoiceApp, tenant: SeededTenant, other_tenant: SeededTenant
) -> None:
    voice_app.script([], [])

    with voice_app.client.websocket_connect(URL) as socket:
        _start(socket, voice_app.token(tenant))
        call_id = _until(socket, "ready")["call_id"]
        _end(socket)

    theirs = voice_app.client.get(
        f"/api/v1/calls/{call_id}", headers=voice_app.headers(other_tenant)
    )
    assert theirs.status_code == 404
    ours = voice_app.client.get(f"/api/v1/calls/{call_id}", headers=voice_app.headers(tenant))
    assert ours.status_code == 200


# --- While the models load ----------------------------------------------------------


def test_mic_audio_is_read_and_discarded_while_models_load(
    voice_app: VoiceApp, tenant: SeededTenant
) -> None:
    """Unread audio backs the connection up until it drops, which hit the first real call."""
    release = threading.Event()
    voice_app.script([], [])
    voice_app.app.state.voice.load = release.wait

    with voice_app.client.websocket_connect(URL) as socket:
        _start(socket, voice_app.token(tenant))
        assert _until(socket, "loading")["type"] == "loading"
        _send_audio(socket, SPEECH + PAUSE)
        release.set()
        _until(socket, "ready")
        _until(socket, "speech_done")
        _end(socket)

    stt: ScriptedSTT = voice_app.app.state.voice.stt
    assert stt.heard == []


def test_hanging_up_while_models_load_starts_no_call(
    voice_app: VoiceApp, tenant: SeededTenant
) -> None:
    release = threading.Event()
    voice_app.script([], [])
    voice_app.app.state.voice.load = release.wait

    with voice_app.client.websocket_connect(URL) as socket:
        _start(socket, voice_app.token(tenant))
        _until(socket, "loading")
        socket.close()
        for _ in range(100):
            if voice_app.app.state.voice_calls == 0:
                break
            time.sleep(0.05)
        release.set()

    calls = voice_app.client.get(
        "/api/v1/calls",
        headers=voice_app.headers(tenant),
        params={
            "start": (datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
            "end": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
        },
    )
    assert calls.status_code == 200, calls.text
    assert [call for call in calls.json() if call["caller_phone"] == PHONE] == []
    assert voice_app.app.state.voice_calls == 0


def test_models_that_cannot_load_end_the_call_with_a_reason(
    voice_app: VoiceApp, tenant: SeededTenant
) -> None:
    def fail() -> None:
        raise OSError("no disk space")

    voice_app.script([], [])
    voice_app.app.state.voice.load = fail

    with voice_app.client.websocket_connect(URL) as socket:
        _start(socket, voice_app.token(tenant))
        _until(socket, "loading")
        with pytest.raises(WebSocketDisconnect) as refused:
            socket.receive_text()

    assert refused.value.code == CLOSE_VOICE_OFF


# --- Protecting the machine ---------------------------------------------------------


def test_when_voice_is_off_it_says_so(voice_app: VoiceApp, tenant: SeededTenant) -> None:
    voice_app.app.state.voice = None

    code = _refused_with(voice_app, lambda socket: _start(socket, voice_app.token(tenant)))

    assert code == CLOSE_VOICE_OFF


def test_too_many_calls_at_once_are_refused(voice_app: VoiceApp, tenant: SeededTenant) -> None:
    voice_app.script([], [])
    voice_app.app.state.voice_calls = voice_app.settings.voice_max_concurrent_calls

    code = _refused_with(voice_app, lambda socket: _start(socket, voice_app.token(tenant)))
    voice_app.app.state.voice_calls = 0

    assert code == CLOSE_BUSY


@pytest.mark.parametrize(
    "audio",
    [bytes(MAX_AUDIO_MESSAGE_BYTES + 2), bytes(101)],
    ids=["too-large", "half-a-sample"],
)
def test_malformed_audio_closes_the_call(
    voice_app: VoiceApp, tenant: SeededTenant, audio: bytes
) -> None:
    voice_app.script([], [])

    with voice_app.client.websocket_connect(URL) as socket:
        _start(socket, voice_app.token(tenant))
        _until(socket, "ready")
        socket.send_bytes(audio)
        with pytest.raises(WebSocketDisconnect) as closed:
            _read_until_closed(socket)

    assert closed.value.code == CLOSE_TOO_LARGE


# --- The test page ------------------------------------------------------------------


def test_the_test_page_is_served_in_development(voice_app: VoiceApp) -> None:
    response = voice_app.client.get("/voice-test")

    assert response.status_code == 200
    assert URL in response.text


def test_the_test_page_is_not_served_in_production(integration_settings: Settings) -> None:
    production = integration_settings.model_copy(update={"app_env": Environment.PROD})
    client = TestClient(create_app(production))  # not started: this needs no database

    assert client.get("/voice-test").status_code == 404


@pytest.fixture
async def other_tenant(app_sessions: Sessions) -> SeededTenant:
    return await seed_tenant(app_sessions)
