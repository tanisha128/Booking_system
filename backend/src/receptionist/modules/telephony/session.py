"""One voice call: audio in, speech detected, a turn taken, speech out, interruptions handled.

Booking rules and safety checks all live in the agent, so a spoken "yes" is treated the same
as a typed one. The caller's audio is never stored, only the transcript, which the agent logs.

A turn runs in a worker, so audio keeps being heard while the agent is thinking or speaking.
"""

import array
import asyncio
import contextlib
import logging
import statistics
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from receptionist.integrations.stt.base import (
    FRAME_BYTES,
    FRAME_MS,
    MIN_CONFIDENCE,
    STTProvider,
    VoiceActivityDetector,
)
from receptionist.integrations.tts.base import TTSProvider
from receptionist.modules.agent.schemas import AgentReply
from receptionist.modules.calls.models import CallEventType
from receptionist.modules.telephony.endpointing import Endpointer, SpeechEnded, SpeechStarted
from receptionist.modules.telephony.speech import spoken_text

logger = logging.getLogger(__name__)

WORDS_PER_SECOND = 2.5  # roughly how fast the voice talks, to estimate what was heard
IDLE_GOODBYE = "I haven't heard anything for a while, so I'll end the call now. Goodbye."
TOO_LONG_GOODBYE = "I'm sorry, this call has reached its time limit. Please call back. Goodbye."
DIDNT_CATCH = "Sorry, I didn't catch that. Could you say it again?"
SOMETHING_WENT_WRONG = "I'm sorry, something went wrong on our side. Please call back."
ONE_MOMENT = "One moment, please."


@dataclass(frozen=True)
class VoiceLimits:
    speech_threshold: float = 0.5
    # Stricter while the agent talks, so its own voice in the mic doesn't count as the caller.
    barge_in_threshold: float = 0.7
    min_speech_ms: int = 192
    barge_in_ms: int = 320
    end_silence_ms: int = 600
    max_speech_ms: int = 30_000
    # More than barge_in_ms: otherwise the first word of an interruption gets clipped.
    pre_roll_ms: int = 512
    partial_every_ms: int = 2_000  # 0 turns live captions off
    audio_chunk_ms: int = 100
    # Audio sent ahead of what's playing. Small, so an interruption stops the voice quickly.
    audio_lead_ms: int = 400
    idle_timeout_ms: int = 60_000
    max_call_ms: int = 600_000
    no_speech_limit: float = 0.6
    # Speech this much quieter than the caller's own is someone else in the room.
    background_loudness: float = 0.25
    # Not so quiet, but speech recognition was unsure of it as well.
    unsure_background_loudness: float = 0.5
    # A first "Hello" can be three times as loud as the rest of the call, so wait for a few.
    loudness_needs: int = 3
    # After this many doubtful ones in a row the next is taken as heard, so a caller who has
    # moved away from the microphone, or is hard to recognise, is never locked out.
    max_doubted: int = 2
    filler_after_ms: int = 2_500  # a longer silence sounds like the line has gone dead


class CallAgent(Protocol):
    """What a voice call needs from the agent. AgentService provides it."""

    async def greet(self, call_id: uuid.UUID) -> str: ...
    async def handle_turn(self, call_id: uuid.UUID, text: str) -> AgentReply: ...
    async def words_to_expect(self) -> str: ...
    async def say(self, call_id: uuid.UUID, text: str) -> None: ...
    async def record(
        self,
        call_id: uuid.UUID,
        event_type: CallEventType,
        payload: dict[str, Any],
        latency_ms: int | None = None,
    ) -> None: ...


class CallTransport(Protocol):
    async def send_json(self, message: dict[str, Any]) -> None: ...
    async def send_audio(self, audio: bytes) -> None: ...


@dataclass
class _Speech:
    text: str
    task: asyncio.Task[None] | None = None
    first_audio_at: float | None = None
    interrupted: bool = False
    repeated: bool = False


@dataclass
class _Utterance:
    pcm: bytes
    provider: str = ""  # which speech recognition answered
    confidence: float = 0.0
    loudness: int = 0


@dataclass(frozen=True)
class _AgentAnswer:
    reply: AgentReply
    finished_at: float
    said_filler: bool


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


def _loudness(pcm: bytes) -> int:
    """The peak of the louder frames. A recording is mostly the silence around the words."""
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    step = FRAME_BYTES // 2
    peaks = sorted(
        max(max(frame), -min(frame))
        for start in range(0, len(samples), step)
        if (frame := samples[start : start + step])
    )
    return peaks[len(peaks) * 9 // 10] if peaks else 0


class VoiceSession:
    def __init__(
        self,
        *,
        call_id: uuid.UUID,
        agent: CallAgent,
        stt: STTProvider,
        tts: TTSProvider,
        vad: VoiceActivityDetector,
        transport: CallTransport,
        limits: VoiceLimits | None = None,
        clock: Callable[[], float] = time.perf_counter,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._call_id = call_id
        self._agent = agent
        self._stt = stt
        self._tts = tts
        self._vad = vad
        self._transport = transport
        self._limits = limits or VoiceLimits()
        self._clock = clock
        self._sleep = sleep
        self._endpointer = Endpointer(
            end_silence_ms=self._limits.end_silence_ms,
            max_speech_ms=self._limits.max_speech_ms,
            pre_roll_ms=self._limits.pre_roll_ms,
        )
        self._buffer = bytearray()
        self._utterances: asyncio.Queue[_Utterance] = asyncio.Queue()
        self._tasks: set[asyncio.Task[None]] = set()
        self._speech: _Speech | None = None
        self._partial: asyncio.Task[None] | None = None
        self._next_partial_ms = 0
        self._in_turn = False
        self._words_to_expect: str | None = None
        self._last_reply = ""
        self._doubted = 0
        self._cut_off: str | None = None  # a reply they may not have heard
        self._callers_loudness: list[int] = []
        self._closing = False  # what's left must be heard in full, so nothing interrupts it
        self._call_ms = 0
        self._idle_ms = 0
        self.finished = asyncio.Event()
        self.end_reason: str | None = None

    # --- Lifecycle ---------------------------------------------------------------------

    async def start(self) -> None:
        await self._transport.send_json(
            {
                "type": "ready",
                "call_id": str(self._call_id),
                "sample_rate": self._tts.sample_rate,
            }
        )
        self._spawn(self._work())
        self._spawn(self._greet())

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    def hang_up(self) -> None:
        self._finish("caller_ended")

    def _spawn(self, work: Any) -> asyncio.Task[Any]:
        task: asyncio.Task[Any] = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _finish(self, reason: str) -> None:
        self.end_reason = self.end_reason or reason
        self.finished.set()

    # --- Audio coming in ---------------------------------------------------------------

    async def feed(self, audio: bytes) -> None:
        """Takes audio in any size of piece. Must be awaited in order."""
        self._buffer += audio
        while len(self._buffer) >= FRAME_BYTES and not self.finished.is_set():
            frame = bytes(self._buffer[:FRAME_BYTES])
            del self._buffer[:FRAME_BYTES]
            await self._on_frame(frame)

    async def _on_frame(self, frame: bytes) -> None:
        if self._closing:
            return
        self._call_ms += FRAME_MS
        talking = self._agent_is_talking()
        limits = self._limits
        threshold = limits.barge_in_threshold if talking else limits.speech_threshold
        # Under a millisecond a frame, so it's fine on the event loop.
        voiced = self._vad.speech_probability(frame) >= threshold
        event = self._endpointer.feed(
            frame,
            voiced=voiced,
            required_ms=limits.barge_in_ms if talking else limits.min_speech_ms,
        )
        if isinstance(event, SpeechStarted):
            await self._on_speech_started()
        elif isinstance(event, SpeechEnded):
            await self._on_speech_ended(event)
        elif self._endpointer.in_speech:
            self._maybe_send_partial()
        self._check_time_limits(talking)

    def _agent_is_talking(self) -> bool:
        return self._speech is not None

    def _caller_is_talking(self) -> bool:
        return self._endpointer.in_speech or not self._utterances.empty()

    async def _on_speech_started(self) -> None:
        self._idle_ms = 0
        self._next_partial_ms = self._limits.partial_every_ms
        await self._transport.send_json({"type": "speech_started"})
        if self._speech is not None:
            await self._interrupt(self._speech)

    async def _on_speech_ended(self, event: SpeechEnded) -> None:
        self._idle_ms = 0
        if self._partial is not None:
            self._partial.cancel()
            self._partial = None
        await self._transport.send_json({"type": "speech_ended"})
        await self._utterances.put(_Utterance(event.pcm))

    def _check_time_limits(self, talking: bool) -> None:
        busy = talking or self._in_turn or self._caller_is_talking()
        self._idle_ms = 0 if busy else self._idle_ms + FRAME_MS
        if self._idle_ms >= self._limits.idle_timeout_ms:
            self._say_goodbye(IDLE_GOODBYE, "idle")
        elif self._call_ms >= self._limits.max_call_ms:
            self._say_goodbye(TOO_LONG_GOODBYE, "time_limit")

    # --- Live captions -----------------------------------------------------------------

    def _maybe_send_partial(self) -> None:
        every = self._limits.partial_every_ms
        pcm = self._endpointer.speech_so_far
        if every <= 0 or self._partial is not None or len(pcm) // 32 < self._next_partial_ms:
            return
        self._next_partial_ms += every
        self._partial = self._spawn(self._send_partial(pcm))

    async def _send_partial(self, pcm: bytes) -> None:
        """Only captions, so a failure here doesn't matter. The final transcript still comes."""
        try:
            result = await self._stt.transcribe(pcm)
            if result.text:
                await self._transport.send_json({"type": "partial", "text": result.text})
        except Exception:
            logger.warning("live caption failed", exc_info=True)
        finally:
            self._partial = None

    # --- Taking a turn -----------------------------------------------------------------

    async def _work(self) -> None:
        try:
            while not self._closing:
                utterance = await self._utterances.get()
                self._in_turn = True
                try:
                    await self._take_turn(utterance)
                finally:
                    self._in_turn = False
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("voice turn failed", extra={"call_id": str(self._call_id)})
            await self._fail()

    async def _take_turn(self, utterance: _Utterance) -> None:
        started = self._clock()
        try:
            transcription = await self._stt.transcribe(utterance.pcm, await self._hint())
        except Exception as exc:
            logger.warning("speech recognition failed", exc_info=True)
            await self._record_error("stt", exc)
            await self._ask_again()
            return
        text = transcription.text.strip()
        heard_at = self._clock()
        utterance.provider = transcription.provider
        utterance.confidence = transcription.confidence
        utterance.loudness = _loudness(utterance.pcm)
        if not text or transcription.no_speech_probability > self._limits.no_speech_limit:
            await self._transport.send_json({"type": "ignored"})
            await self._repeat_what_was_cut_off()
            return
        if self._is_someone_else(utterance):
            await self._transport.send_json({"type": "ignored"})
            await self._repeat_what_was_cut_off()
            return
        self._cut_off = None
        await self._transport.send_json({"type": "transcript", "text": text})
        answer = await self._ask_agent(text)
        reply = answer.reply
        await self._send_reply(reply.text, handed_off=reply.handed_off)
        self._closing = reply.handed_off  # the caller must hear all of this
        speech = await self._reply_aloud(reply.text)
        await self._record_turn(utterance, started, heard_at, answer, speech)
        if reply.handed_off:
            self._finish("handed_off")

    async def _hint(self) -> str:
        """Without the clinic's own words, "Doctor Mehta" was heard as "That's a matter"."""
        if self._words_to_expect is None:
            try:
                self._words_to_expect = await self._agent.words_to_expect()
            except Exception:
                logger.warning("no speech hint", exc_info=True)
                self._words_to_expect = ""
        return f"{self._words_to_expect} {self._last_reply}".strip()

    def _is_someone_else(self, utterance: _Utterance) -> bool:
        """Someone talking nearby reached the agent as things the caller never said."""
        if self._is_background(utterance) and self._doubted < self._limits.max_doubted:
            self._doubted += 1
            # Numbers only: these may be somebody else's words.
            logger.info(
                "speech ignored",
                extra={
                    "call_id": str(self._call_id),
                    "confidence": round(utterance.confidence, 2),
                    "loudness": utterance.loudness,
                },
            )
            return True
        self._doubted = 0
        self._callers_loudness.append(utterance.loudness)
        return False

    def _is_background(self, utterance: _Utterance) -> bool:
        limits = self._limits
        if len(self._callers_loudness) < limits.loudness_needs:
            return False
        unsure = utterance.confidence < MIN_CONFIDENCE
        share = limits.unsure_background_loudness if unsure else limits.background_loudness
        return utterance.loudness < statistics.median(self._callers_loudness[-5:]) * share

    async def _repeat_what_was_cut_off(self) -> bool:
        """A noise stopped the reply, or it would have been followed by silence. Once only."""
        if self._cut_off is None or self._caller_is_talking():
            return False
        text, self._cut_off = self._cut_off, None
        await self._speak(text, repeated=True)
        return True

    async def _ask_again(self) -> None:
        await self._agent.say(self._call_id, DIDNT_CATCH)
        await self._send_reply(DIDNT_CATCH, handed_off=False)
        await self._speak(DIDNT_CATCH)

    async def _ask_agent(self, text: str) -> _AgentAnswer:
        """The filler isn't logged as a reply: it can fall between a tool call and its result,
        and the model needs those together. The turn's latency record notes that it was said.
        """
        finished: list[float] = []
        turn = self._spawn(self._agent.handle_turn(self._call_id, text))
        turn.add_done_callback(lambda _: finished.append(self._clock()))
        await asyncio.wait({turn}, timeout=self._limits.filler_after_ms / 1000)
        said_filler = not turn.done() and not self._caller_is_talking()
        if said_filler:
            await self._transport.send_json({"type": "filler", "text": ONE_MOMENT})
            await self._speak(ONE_MOMENT)
        reply: AgentReply = await turn
        return _AgentAnswer(reply, finished[0], said_filler)

    async def _reply_aloud(self, text: str) -> _Speech | None:
        """They've started talking again, so don't talk over them. The agent is told."""
        if self._caller_is_talking() and not self._closing:
            self._cut_off = text
            await self._record_interruption(text, heard="", spoken_ms=0)
            return None
        return await self._speak(text)

    async def _send_reply(self, text: str, *, handed_off: bool) -> None:
        self._last_reply = text
        await self._transport.send_json({"type": "reply", "text": text, "handed_off": handed_off})

    async def _greet(self) -> None:
        text = await self._agent.greet(self._call_id)
        await self._send_reply(text, handed_off=False)
        await self._speak(text)

    def _say_goodbye(self, text: str, reason: str) -> None:
        self._closing = True
        self._spawn(self._goodbye(text, reason))

    async def _goodbye(self, text: str, reason: str) -> None:
        await self._agent.say(self._call_id, text)
        await self._send_reply(text, handed_off=False)
        await self._speak(text)
        self._finish(reason)

    async def _fail(self) -> None:
        self._closing = True
        with contextlib.suppress(Exception):
            await self._transport.send_json({"type": "reply", "text": SOMETHING_WENT_WRONG})
            await self._speak(SOMETHING_WENT_WRONG)
        self._finish("error")

    # --- Speaking and being interrupted ------------------------------------------------

    async def _speak(self, text: str, *, repeated: bool = False) -> _Speech:
        if self._speech is not None:
            await self._interrupt(self._speech)
        speech = _Speech(spoken_text(text), repeated=repeated)
        self._speech = speech
        speech.task = self._spawn(self._stream(speech))
        await asyncio.wait({speech.task})
        if self._speech is speech:
            self._speech = None
        return speech

    async def _stream(self, speech: _Speech) -> None:
        """Send at about the pace it plays, so stopping mid-sentence loses very little."""
        limits = self._limits
        bytes_per_second = self._tts.sample_rate * 2
        chunk_bytes = bytes_per_second * limits.audio_chunk_ms // 1000
        sent = 0
        try:
            async for audio in self._tts.synthesize(speech.text):
                for start in range(0, len(audio), chunk_bytes):
                    await self._transport.send_audio(audio[start : start + chunk_bytes])
                    if speech.first_audio_at is None:
                        speech.first_audio_at = self._clock()
                    sent += len(audio[start : start + chunk_bytes])
                    ahead = sent / bytes_per_second - (self._clock() - speech.first_audio_at)
                    if ahead > limits.audio_lead_ms / 1000:
                        await self._sleep(ahead - limits.audio_lead_ms / 1000)
            if speech.first_audio_at is not None:
                # Still "talking" until it has played, so a late interruption counts.
                left = sent / bytes_per_second - (self._clock() - speech.first_audio_at)
                if left > 0:
                    await self._sleep(left)
            await self._transport.send_json({"type": "speech_done"})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # The caller can still read the reply on screen, and the call carries on.
            logger.warning("speech output failed", exc_info=True)
            await self._record_error("tts", exc)
            await self._transport.send_json({"type": "error", "code": "tts_failed"})

    async def _interrupt(self, speech: _Speech) -> None:
        speech.interrupted = True
        if not speech.repeated and speech.text != ONE_MOMENT:
            self._cut_off = speech.text
        if speech.task is not None:
            speech.task.cancel()
        self._speech = None
        await self._transport.send_json({"type": "stop_audio"})
        spoken = 0.0 if speech.first_audio_at is None else self._clock() - speech.first_audio_at
        words = speech.text.split()
        heard = " ".join(words[: int(spoken * WORDS_PER_SECOND)])
        await self._record_interruption(speech.text, heard=heard, spoken_ms=_ms(spoken))

    # --- The record --------------------------------------------------------------------

    async def _record_interruption(self, text: str, *, heard: str, spoken_ms: int) -> None:
        await self._record(
            CallEventType.BARGE_IN, {"reply": text, "heard": heard, "spoken_ms": spoken_ms}
        )

    async def _record_turn(
        self,
        utterance: _Utterance,
        started: float,
        heard_at: float,
        answer: _AgentAnswer,
        speech: _Speech | None,
    ) -> None:
        """Latency for one turn, measured from when the caller stopped speaking."""
        first_audio = speech.first_audio_at if speech else None
        wait = self._limits.end_silence_ms
        replied_at = answer.finished_at
        total_ms = None if first_audio is None else wait + _ms(first_audio - started)
        metrics = {
            "speech_ms": len(utterance.pcm) // 32,
            "end_silence_ms": wait,
            "stt_ms": _ms(heard_at - started),
            "agent_ms": _ms(replied_at - heard_at),
            "tts_first_audio_ms": None if first_audio is None else _ms(first_audio - replied_at),
            "total_ms": total_ms,
            "spoken": first_audio is not None,
            "interrupted": bool(speech and speech.interrupted),
            "said_filler": answer.said_filler,
            "stt_provider": utterance.provider,
            "stt_confidence": round(utterance.confidence, 2),
            "loudness": utterance.loudness,
        }
        await self._record(CallEventType.VOICE_TURN, metrics, total_ms)
        await self._transport.send_json({"type": "metrics", **metrics})

    async def _record_error(self, kind: str, exc: Exception) -> None:
        await self._record(CallEventType.ERROR, {"kind": kind, "detail": type(exc).__name__})

    async def _record(
        self, event_type: CallEventType, payload: dict[str, Any], latency_ms: int | None = None
    ) -> None:
        """Losing a log line shouldn't drop a caller, so a failure here is only logged."""
        try:
            await self._agent.record(self._call_id, event_type, payload, latency_ms)
        except Exception:
            logger.exception("could not record voice event", extra={"type": event_type.value})
