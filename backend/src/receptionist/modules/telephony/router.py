"""Browser voice calls over a WebSocket, and a small page for trying them.

Caller identity is what the owner or manager types in, like the text agent's test route. In
production it comes from the dialed number and caller ID, never from the model.

The connection carries mic audio as binary messages, 16 kHz 16-bit mono, and speech back as
binary messages at the rate given in the "ready" message. Everything else is JSON.
"""

import asyncio
import contextlib
import json
import logging
import uuid
from pathlib import Path
from typing import Any, cast

from fastapi import APIRouter, WebSocket
from fastapi.responses import HTMLResponse
from pydantic import ValidationError
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.websockets import WebSocketDisconnect, WebSocketState

from receptionist.core.config import Settings
from receptionist.core.errors import UnauthenticatedError
from receptionist.core.security import Principal, Role, decode_access_token
from receptionist.integrations.llm.base import LLMClient
from receptionist.modules.agent.service import AgentService
from receptionist.modules.guest.service import TEST_CALLS_USED_UP, allow_test_call
from receptionist.modules.telephony.providers import VoiceProviders
from receptionist.modules.telephony.schemas import (
    NEEDS_COUNTRY_CODE,
    VoiceStart,
    international_number,
)
from receptionist.modules.telephony.session import VoiceLimits, VoiceSession

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/voice", tags=["voice"])
page_router = APIRouter(tags=["voice"])

CLOSE_BAD_REQUEST = 4400
CLOSE_UNAUTHENTICATED = 4401
CLOSE_FORBIDDEN = 4403
CLOSE_BUSY = 4429
CLOSE_VOICE_OFF = 4503
CLOSE_TOO_LARGE = 1009

START_TIMEOUT_SECONDS = 10
MAX_AUDIO_MESSAGE_BYTES = 16_000  # half a second: the page sends far smaller pieces
TEST_PAGE = Path(__file__).with_name("voice_test.html")

_finishing: set[asyncio.Task[None]] = set()  # asyncio only keeps weak references to tasks


class _Transport:
    """Audio and messages come from different tasks, and sends mustn't interleave."""

    def __init__(self, websocket: WebSocket) -> None:
        self._websocket = websocket
        self._lock = asyncio.Lock()

    async def send_json(self, message: dict[str, Any]) -> None:
        await self._send({"type": "websocket.send", "text": json.dumps(message)})

    async def send_audio(self, audio: bytes) -> None:
        await self._send({"type": "websocket.send", "bytes": audio})

    async def _send(self, message: dict[str, Any]) -> None:
        async with self._lock:
            # A caller who hung up is normal, and the receive loop notices it.
            with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                if self._websocket.application_state is WebSocketState.CONNECTED:
                    await self._websocket.send(message)


async def _read_start(websocket: WebSocket) -> VoiceStart | None:
    try:
        async with asyncio.timeout(START_TIMEOUT_SECONDS):
            return VoiceStart.model_validate_json(await websocket.receive_text())
    except (TimeoutError, ValidationError, KeyError, ValueError):
        return None


def _authenticate(start: VoiceStart, settings: Settings) -> tuple[Principal | None, int]:
    try:
        principal = decode_access_token(start.token, settings)
    except UnauthenticatedError:
        return None, CLOSE_UNAUTHENTICATED
    if principal.role not in {Role.OWNER, Role.MANAGER}:
        return None, CLOSE_FORBIDDEN
    return principal, 0


async def _load_models(websocket: WebSocket, voice: VoiceProviders) -> bool:
    """False if the caller left, or the models couldn't load.

    A microphone never stops sending. Left unread, the connection backs up until it drops, so
    audio is read and thrown away until the call can actually listen.
    """
    await websocket.send_json({"type": "loading"})
    loading = asyncio.create_task(asyncio.to_thread(voice.load))
    while not loading.done():
        receive = asyncio.create_task(websocket.receive())
        await asyncio.wait({receive, loading}, return_when=asyncio.FIRST_COMPLETED)
        if not receive.done():
            receive.cancel()
        elif receive.result()["type"] == "websocket.disconnect":
            return False
    try:
        loading.result()
    except Exception:
        logger.exception("voice models failed to load")
        await websocket.close(CLOSE_VOICE_OFF, "The speech models could not be loaded.")
        return False
    return True


async def _pump_audio(websocket: WebSocket, session: VoiceSession) -> None:
    """Runs until the caller hangs up or the session decides the call is over."""
    finished = asyncio.create_task(session.finished.wait())
    try:
        while True:
            receive = asyncio.create_task(websocket.receive())
            done, _ = await asyncio.wait({receive, finished}, return_when=asyncio.FIRST_COMPLETED)
            if finished in done:
                receive.cancel()
                return
            message = receive.result()
            if message["type"] == "websocket.disconnect":
                return
            audio = message.get("bytes")
            if audio is not None:
                if len(audio) > MAX_AUDIO_MESSAGE_BYTES or len(audio) % 2:
                    await websocket.close(CLOSE_TOO_LARGE)
                    return
                await session.feed(audio)
            elif _is_end_message(message.get("text")):
                session.hang_up()
                return
    finally:
        finished.cancel()


def _is_end_message(text: str | None) -> bool:
    try:
        return bool(text) and json.loads(cast(str, text)).get("type") == "end"
    except (ValueError, AttributeError):
        return False


async def _finish_call(session: VoiceSession, agent: AgentService, call: uuid.UUID) -> None:
    await session.close()
    # Also frees any time still held for this call.
    await agent.end_call(call)


async def _finish_even_if_cancelled(
    session: VoiceSession, agent: AgentService, call: uuid.UUID
) -> None:
    """A dropped connection can cancel this handler. A call left open would keep its hold."""
    finishing = asyncio.create_task(_finish_call(session, agent, call))
    _finishing.add(finishing)
    finishing.add_done_callback(_finishing.discard)
    await asyncio.shield(finishing)


async def _run_call(
    websocket: WebSocket,
    principal: Principal,
    start: VoiceStart,
    voice: VoiceProviders,
) -> None:
    state = websocket.app.state
    sessions = cast(async_sessionmaker[AsyncSession], state.session_factory)
    agent = AgentService(sessions, cast(LLMClient, state.llm), principal.tenant_id)
    settings = cast(Settings, state.settings)
    if not await _load_models(websocket, voice):
        return
    vad = await asyncio.to_thread(voice.new_vad)
    call = await agent.start_call(start.caller_phone)
    session = VoiceSession(
        call_id=call.id,
        agent=agent,
        stt=voice.stt,
        tts=voice.tts,
        vad=vad,
        transport=_Transport(websocket),
        limits=VoiceLimits(
            end_silence_ms=settings.voice_end_silence_ms,
            partial_every_ms=VoiceLimits.partial_every_ms if voice.live_captions else 0,
        ),
    )
    try:
        await session.start()
        await _pump_audio(websocket, session)
    finally:
        await _finish_even_if_cancelled(session, agent, call.id)
    if session.end_reason and websocket.application_state is WebSocketState.CONNECTED:
        await websocket.send_json({"type": "call_ended", "reason": session.end_reason})
        await websocket.close()


@router.websocket("/calls")
async def voice_call(websocket: WebSocket) -> None:
    await websocket.accept()
    state = websocket.app.state
    start = await _read_start(websocket)
    if start is None:
        await websocket.close(CLOSE_BAD_REQUEST)
        return
    principal, refusal = _authenticate(start, cast(Settings, state.settings))
    if principal is None:
        await websocket.close(refusal)
        return
    phone = international_number(start.caller_phone)
    if phone is None:
        # Said before the call starts, not at the end of a conversation that can't book.
        await websocket.close(CLOSE_BAD_REQUEST, NEEDS_COUNTRY_CODE)
        return
    start = start.model_copy(update={"caller_phone": phone})
    voice = cast(VoiceProviders | None, state.voice)
    if voice is None:
        await websocket.close(CLOSE_VOICE_OFF, "Voice is switched off. Set VOICE_ENABLED=true.")
        return
    settings = cast(Settings, state.settings)
    if state.voice_calls >= settings.voice_max_concurrent_calls:
        await websocket.close(CLOSE_BUSY, "Too many voice calls right now.")
        return
    sessions = cast(async_sessionmaker[AsyncSession], state.session_factory)
    if not await allow_test_call(sessions, cast(Redis, state.redis), settings, principal.tenant_id):
        await websocket.close(CLOSE_BUSY, TEST_CALLS_USED_UP)
        return
    state.voice_calls += 1
    try:
        await _run_call(websocket, principal, start, voice)
    except WebSocketDisconnect:
        logger.info("caller disconnected during call setup")
    finally:
        state.voice_calls -= 1


@page_router.get("/voice-test", include_in_schema=False)
async def voice_test_page() -> HTMLResponse:
    return HTMLResponse(TEST_PAGE.read_text(encoding="utf-8"))
