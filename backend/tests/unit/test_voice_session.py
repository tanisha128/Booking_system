"""One voice call, with fake speech: fast, repeatable, and no audio hardware or models."""

import array
import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest

from receptionist.integrations.stt.base import FRAME_BYTES, FRAME_MS, Transcription
from receptionist.integrations.stt.fake import LoudnessVAD, ScriptedSTT, loud_frame, quiet_frame
from receptionist.integrations.tts.fake import BYTES_PER_SECOND, FakeTTS
from receptionist.modules.agent.schemas import AgentReply
from receptionist.modules.calls.models import CallEventType
from receptionist.modules.telephony.session import (
    DIDNT_CATCH,
    IDLE_GOODBYE,
    ONE_MOMENT,
    TOO_LONG_GOODBYE,
    VoiceLimits,
    VoiceSession,
)

GREETING = "Hello there."
LIMITS = VoiceLimits(partial_every_ms=0)
SPEECH_FRAMES = VoiceLimits().min_speech_ms // FRAME_MS + 1
BARGE_IN_FRAMES = VoiceLimits().barge_in_ms // FRAME_MS + 1
END_FRAMES = VoiceLimits().end_silence_ms // FRAME_MS + 1


class FakeTime:
    """Sleeping moves the clock instantly, so pacing can be checked without waiting."""

    def __init__(self) -> None:
        self.now = 0.0

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        await asyncio.sleep(0)


class FakeAgent:
    def __init__(self, *replies: AgentReply | Exception) -> None:
        self._replies = list(replies)
        self.turns: list[str] = []
        self.said: list[str] = []
        self.events: list[tuple[CallEventType, dict[str, Any], int | None]] = []
        self.hold_turn: asyncio.Event | None = None
        self.record_fails = False

    async def greet(self, call_id: uuid.UUID) -> str:
        return GREETING

    async def handle_turn(self, call_id: uuid.UUID, text: str) -> AgentReply:
        self.turns.append(text)
        if self.hold_turn is not None:
            await self.hold_turn.wait()
        reply = self._replies.pop(0) if self._replies else AgentReply(text="Okay.")
        if isinstance(reply, Exception):
            raise reply
        return reply

    async def words_to_expect(self) -> str:
        return "Doctor Mehta."

    async def say(self, call_id: uuid.UUID, text: str) -> None:
        self.said.append(text)

    async def record(
        self,
        call_id: uuid.UUID,
        event_type: CallEventType,
        payload: dict[str, Any],
        latency_ms: int | None = None,
    ) -> None:
        if self.record_fails:
            raise RuntimeError("the database is down")
        self.events.append((event_type, payload, latency_ms))

    def of_type(self, event_type: CallEventType) -> list[dict[str, Any]]:
        return [payload for kind, payload, _ in self.events if kind is event_type]


class FakeTransport:
    def __init__(self, time: FakeTime) -> None:
        self._time = time
        self.messages: list[dict[str, Any]] = []
        self.audio: list[tuple[float, bytes]] = []

    async def send_json(self, message: dict[str, Any]) -> None:
        self.messages.append(message)

    async def send_audio(self, audio: bytes) -> None:
        self.audio.append((self._time.now, audio))

    def types(self) -> list[str]:
        return [message["type"] for message in self.messages]

    def of_type(self, kind: str) -> list[dict[str, Any]]:
        return [message for message in self.messages if message["type"] == kind]


class Call:
    """A running session, and the fakes around it."""

    def __init__(
        self,
        agent: FakeAgent,
        stt: ScriptedSTT,
        tts: FakeTTS,
        vad: LoudnessVAD,
        limits: VoiceLimits,
    ) -> None:
        self.time = FakeTime()
        self.agent = agent
        self.stt = stt
        self.tts = tts
        self.vad = vad
        self.transport = FakeTransport(self.time)
        self.session = VoiceSession(
            call_id=uuid.uuid4(),
            agent=agent,
            stt=stt,
            tts=tts,
            vad=vad,
            transport=self.transport,
            limits=limits,
            clock=self.time.clock,
            sleep=self.time.sleep,
        )

    async def settle(self) -> None:
        for _ in range(300):
            await asyncio.sleep(0)

    async def talk(self, frames: int = SPEECH_FRAMES + 5) -> None:
        for _ in range(frames):
            await self.session.feed(loud_frame())

    async def talk_loudly(self) -> None:
        """Three times as loud as `loud_frame`, so that sounds like someone further away."""
        frame = array.array("h", [30_000] * (FRAME_BYTES // 2)).tobytes()
        for _ in range(SPEECH_FRAMES + 5):
            await self.session.feed(frame)
        await self.quiet()
        await self.settle()

    async def quiet(self, frames: int = END_FRAMES) -> None:
        for _ in range(frames):
            await self.session.feed(quiet_frame())

    async def say_something(self) -> None:
        await self.talk()
        await self.quiet()
        await self.settle()


@pytest.fixture
async def make_call() -> AsyncIterator[Any]:
    running: list[Call] = []

    async def build(
        *replies: AgentReply | Exception,
        stt: list[str | Transcription | Exception] | None = None,
        tts: FakeTTS | None = None,
        limits: VoiceLimits = LIMITS,
        vad: LoudnessVAD | None = None,
        agent: FakeAgent | None = None,
    ) -> Call:
        call = Call(
            agent or FakeAgent(*replies),
            ScriptedSTT(stt if stt is not None else ["hello"]),
            tts or FakeTTS(),
            vad or LoudnessVAD(),
            limits,
        )
        running.append(call)
        await call.session.start()
        await call.settle()
        return call

    yield build
    for call in running:
        await call.session.close()


# --- A normal call ------------------------------------------------------------------


async def test_the_call_opens_with_a_greeting(make_call: Any) -> None:
    call = await make_call()

    assert call.transport.messages[0]["type"] == "ready"
    assert call.transport.messages[0]["sample_rate"] == call.tts.sample_rate
    assert call.tts.spoken == [GREETING]
    assert call.transport.audio


async def test_a_full_turn(make_call: Any) -> None:
    call = await make_call(AgentReply(text="Your slot is at 14:30."), stt=["book me in"])

    await call.say_something()

    assert call.agent.turns == ["book me in"]
    assert call.transport.of_type("transcript") == [{"type": "transcript", "text": "book me in"}]
    assert call.transport.of_type("reply")[-1]["text"] == "Your slot is at 14:30."
    assert call.tts.spoken[-1] == "Your slot is at 2:30 PM."


async def test_audio_can_arrive_in_any_size_of_piece(make_call: Any) -> None:
    call = await make_call(stt=["hello"])
    audio = loud_frame() * (SPEECH_FRAMES + 5) + quiet_frame() * END_FRAMES

    for start in range(0, len(audio), 700):
        await call.session.feed(audio[start : start + 700])
    await call.settle()

    assert call.agent.turns == ["hello"]
    assert len(call.stt.heard[0]) % FRAME_BYTES == 0


async def test_a_second_turn_works_the_same_way(make_call: Any) -> None:
    call = await make_call(stt=["one", "two"])

    await call.say_something()
    await call.say_something()

    assert call.agent.turns == ["one", "two"]


# --- What doesn't count as speech ---------------------------------------------------


async def test_a_short_noise_is_ignored(make_call: Any) -> None:
    call = await make_call()

    await call.talk(SPEECH_FRAMES - 3)
    await call.quiet()
    await call.settle()

    assert call.stt.heard == []


@pytest.mark.parametrize(
    "result",
    ["", Transcription("Thanks for watching.", no_speech_probability=0.9)],
    ids=["empty", "probably-invented-from-noise"],
)
async def test_a_transcript_that_cannot_be_trusted_never_reaches_the_agent(
    result: str | Transcription, make_call: Any
) -> None:
    call = await make_call(stt=[result])

    await call.say_something()

    assert call.agent.turns == []
    assert "ignored" in call.transport.types()


# --- Being interrupted --------------------------------------------------------------


async def test_talking_over_a_reply_stops_it_and_logs_what_was_heard(make_call: Any) -> None:
    tts = FakeTTS()
    long_reply = "one two three four five six seven eight nine ten"
    call = await make_call(AgentReply(text=long_reply), tts=tts)
    held = asyncio.Event()
    tts.hold_after_first_word = held

    await call.say_something()
    call.time.now += 1.0  # a second of it has played
    sent_before = len(call.transport.audio)
    await call.talk(BARGE_IN_FRAMES)
    await call.settle()
    held.set()
    await call.settle()

    assert "stop_audio" in call.transport.types()
    [interrupted] = call.agent.of_type(CallEventType.BARGE_IN)
    assert interrupted["reply"] == long_reply
    assert interrupted["heard"] == "one two"
    assert 1000 <= interrupted["spoken_ms"] <= 1200
    assert len(call.transport.audio) == sent_before
    assert "speech_done" not in call.transport.types()[-3:]


async def test_interrupting_the_greeting_works_too(make_call: Any) -> None:
    tts = FakeTTS()
    tts.hold_after_first_word = asyncio.Event()
    call = await make_call(tts=tts)

    await call.talk(BARGE_IN_FRAMES)
    await call.settle()

    assert "stop_audio" in call.transport.types()


async def test_a_brief_noise_does_not_interrupt(make_call: Any) -> None:
    tts = FakeTTS()
    tts.hold_after_first_word = asyncio.Event()
    call = await make_call(tts=tts)

    await call.talk(BARGE_IN_FRAMES - 3)
    await call.quiet(1)
    await call.settle()

    assert "stop_audio" not in call.transport.types()


async def test_its_own_voice_in_the_mic_does_not_interrupt(make_call: Any) -> None:
    """Quieter, so less certain to be speech. That's enough to start a turn, not to interrupt."""
    tts = FakeTTS()
    tts.hold_after_first_word = asyncio.Event()
    vad = LoudnessVAD(loud_probability=0.6)
    call = await make_call(tts=tts, vad=vad)

    await call.talk(BARGE_IN_FRAMES + 5)
    await call.settle()

    assert "stop_audio" not in call.transport.types()


async def test_the_same_uncertain_sound_counts_when_the_agent_is_quiet(make_call: Any) -> None:
    call = await make_call(stt=["hello"], vad=LoudnessVAD(loud_probability=0.6))

    await call.say_something()

    assert call.agent.turns == ["hello"]


async def test_a_reply_nobody_was_listening_to_is_not_spoken(make_call: Any) -> None:
    """They started talking while the agent thought, so it mustn't talk over them."""
    agent = FakeAgent(AgentReply(text="Shall I book it?"))
    agent.hold_turn = asyncio.Event()
    call = await make_call(stt=["one", "two"], agent=agent)
    spoken_before = list(call.tts.spoken)

    await call.say_something()
    await call.talk()
    await call.settle()
    agent.hold_turn.set()
    await call.settle()

    assert call.tts.spoken == spoken_before
    [unheard] = agent.of_type(CallEventType.BARGE_IN)
    assert unheard["heard"] == ""
    assert unheard["reply"] == "Shall I book it?"


# --- When the agent is slow ---------------------------------------------------------


async def test_a_slow_agent_says_one_moment_instead_of_leaving_silence(make_call: Any) -> None:
    agent = FakeAgent(AgentReply(text="Your slot is ready."))
    agent.hold_turn = asyncio.Event()
    call = await make_call(agent=agent, limits=VoiceLimits(partial_every_ms=0, filler_after_ms=5))

    await call.say_something()
    await asyncio.sleep(0.03)
    await call.settle()

    assert call.tts.spoken[-1] == ONE_MOMENT
    assert call.transport.of_type("filler") == [{"type": "filler", "text": ONE_MOMENT}]
    assert call.transport.of_type("reply")[-1]["text"] == GREETING

    agent.hold_turn.set()
    await call.settle()

    assert call.tts.spoken[-1] == "Your slot is ready."
    [metrics] = agent.of_type(CallEventType.VOICE_TURN)
    assert metrics["said_filler"] is True


async def test_the_filler_is_not_logged_as_a_reply(make_call: Any) -> None:
    """It can fall between a tool call and its result, which the model needs side by side."""
    agent = FakeAgent(AgentReply(text="Done."))
    agent.hold_turn = asyncio.Event()
    call = await make_call(agent=agent, limits=VoiceLimits(partial_every_ms=0, filler_after_ms=5))

    await call.say_something()
    await asyncio.sleep(0.03)
    agent.hold_turn.set()
    await call.settle()

    assert agent.said == []


async def test_a_quick_agent_needs_no_filler(make_call: Any) -> None:
    call = await make_call(AgentReply(text="Done."))

    await call.say_something()

    assert ONE_MOMENT not in call.tts.spoken
    [metrics] = call.agent.of_type(CallEventType.VOICE_TURN)
    assert metrics["said_filler"] is False


async def test_no_filler_while_the_caller_is_talking(make_call: Any) -> None:
    agent = FakeAgent(AgentReply(text="Done."))
    agent.hold_turn = asyncio.Event()
    call = await make_call(
        stt=["one", "two"], agent=agent, limits=VoiceLimits(partial_every_ms=0, filler_after_ms=500)
    )

    await call.say_something()
    await call.talk()
    await asyncio.sleep(0.6)  # past when the filler would have been said
    await call.settle()

    assert ONE_MOMENT not in call.tts.spoken


async def test_the_agents_time_does_not_include_the_filler(make_call: Any) -> None:
    """The agent finishes while the filler is still playing, and only its own time counts."""
    agent = FakeAgent(AgentReply(text="Done."))
    agent.hold_turn = asyncio.Event()
    tts = FakeTTS()
    call = await make_call(
        agent=agent, tts=tts, limits=VoiceLimits(partial_every_ms=0, filler_after_ms=5)
    )
    tts.hold_after_first_word = asyncio.Event()

    await call.say_something()
    await asyncio.sleep(0.03)
    await call.settle()
    agent.hold_turn.set()
    await call.settle()
    finished_by = call.time.now
    tts.hold_after_first_word.set()
    await call.settle()

    assert call.time.now - finished_by >= 1.0  # the rest of the filler played after that
    [metrics] = agent.of_type(CallEventType.VOICE_TURN)
    assert metrics["agent_ms"] <= 200


# --- Messages that must be heard ----------------------------------------------------


async def test_a_handoff_message_cannot_be_interrupted(make_call: Any) -> None:
    """ "Call your local emergency number" has to be heard in full."""
    tts = FakeTTS()
    call = await make_call(
        AgentReply(text="Please call emergency services.", handed_off=True), tts=tts
    )
    tts.hold_after_first_word = asyncio.Event()

    await call.say_something()
    await call.talk(BARGE_IN_FRAMES + 5)
    await call.settle()

    assert "stop_audio" not in call.transport.types()
    assert call.agent.of_type(CallEventType.BARGE_IN) == []
    tts.hold_after_first_word.set()
    await call.settle()
    assert call.session.finished.is_set()
    assert call.session.end_reason == "handed_off"


async def test_nothing_more_is_heard_after_a_handoff(make_call: Any) -> None:
    call = await make_call(
        AgentReply(text="Passing you over.", handed_off=True), stt=["one", "two"]
    )

    await call.say_something()
    await call.say_something()

    assert call.agent.turns == ["one"]


# --- The latency record -------------------------------------------------------------


async def test_every_spoken_turn_records_its_latency(make_call: Any) -> None:
    class SlowSTT(ScriptedSTT):
        async def transcribe(self, pcm: bytes, hint: str = "") -> Transcription:
            call.time.now += 0.5
            return await super().transcribe(pcm, hint)

    class SlowAgent(FakeAgent):
        async def handle_turn(self, call_id: uuid.UUID, text: str) -> AgentReply:
            call.time.now += 1.5
            return await super().handle_turn(call_id, text)

    call = await make_call(agent=SlowAgent())
    call.session._stt = SlowSTT(["hello"])
    await call.settle()

    await call.say_something()

    [metrics] = call.agent.of_type(CallEventType.VOICE_TURN)
    assert metrics["end_silence_ms"] == LIMITS.end_silence_ms
    assert metrics["stt_ms"] == 500
    assert metrics["agent_ms"] == 1500
    assert metrics["tts_first_audio_ms"] == 0
    assert metrics["total_ms"] == LIMITS.end_silence_ms + 2000
    assert metrics["speech_ms"] > 0
    assert metrics["spoken"] is True
    assert metrics["interrupted"] is False
    [(_, _, latency)] = [e for e in call.agent.events if e[0] is CallEventType.VOICE_TURN]
    assert latency == metrics["total_ms"]
    assert call.transport.of_type("metrics")[0]["total_ms"] == metrics["total_ms"]


async def test_failing_to_log_does_not_drop_the_caller(make_call: Any) -> None:
    agent = FakeAgent(AgentReply(text="Okay."))
    agent.record_fails = True
    call = await make_call(stt=["hello"], agent=agent)

    await call.say_something()

    assert call.tts.spoken[-1] == "Okay."
    assert not call.session.finished.is_set()


# --- Speaking at the right pace -----------------------------------------------------


async def test_audio_is_never_sent_far_ahead_of_what_has_played(make_call: Any) -> None:
    """Otherwise an interruption would leave seconds of speech queued in the browser."""
    limits = VoiceLimits(partial_every_ms=0, audio_lead_ms=400, audio_chunk_ms=100)
    call = await make_call(AgentReply(text="one two three four five six"), limits=limits)
    call.transport.audio.clear()
    started = call.time.now

    await call.say_something()

    sent = 0
    for at, audio in call.transport.audio:
        ahead = sent / BYTES_PER_SECOND - (at - started)
        assert ahead <= 0.4 + 0.1 + 0.001
        sent += len(audio)
    assert sent == BYTES_PER_SECOND * 3


async def test_the_agent_is_still_talking_until_the_audio_has_played(make_call: Any) -> None:
    """So an interruption in the last moments still counts."""
    call = await make_call(AgentReply(text="one two three four"))
    call.transport.messages.clear()
    before = call.time.now

    await call.say_something()

    assert "speech_done" in call.transport.types()
    assert call.time.now - before >= 2.0


# --- When things go wrong -----------------------------------------------------------


async def test_when_speech_recognition_fails_the_caller_is_asked_again(make_call: Any) -> None:
    call = await make_call(AgentReply(text="Okay."), stt=[RuntimeError("model crashed"), "hello"])

    await call.say_something()
    await call.settle()

    assert call.agent.said == [DIDNT_CATCH]
    assert call.tts.spoken[-1] == DIDNT_CATCH
    [problem] = call.agent.of_type(CallEventType.ERROR)
    assert problem == {"kind": "stt", "detail": "RuntimeError"}

    await call.say_something()

    assert call.agent.turns == ["hello"]


async def test_when_speech_output_fails_the_call_carries_on(make_call: Any) -> None:
    call = await make_call(stt=["one", "two"], tts=FakeTTS(fail_with=RuntimeError("no voice")))

    await call.say_something()
    await call.say_something()

    assert call.agent.turns == ["one", "two"]
    assert "tts_failed" in [m["code"] for m in call.transport.of_type("error")]
    assert {"kind": "tts", "detail": "RuntimeError"} in call.agent.of_type(CallEventType.ERROR)


async def test_when_the_agent_fails_the_call_ends_cleanly(make_call: Any) -> None:
    call = await make_call(RuntimeError("the database is down"))

    await call.say_something()

    assert call.session.finished.is_set()
    assert call.session.end_reason == "error"


# --- Limits -------------------------------------------------------------------------


async def test_a_silent_caller_is_told_and_the_call_ends(make_call: Any) -> None:
    limits = VoiceLimits(partial_every_ms=0, idle_timeout_ms=FRAME_MS * 5)
    call = await make_call(limits=limits)

    await call.quiet(6)
    await call.settle()

    assert call.agent.said == [IDLE_GOODBYE]
    assert call.tts.spoken[-1] == IDLE_GOODBYE
    assert call.session.end_reason == "idle"


async def test_someone_speaking_is_not_idle(make_call: Any) -> None:
    limits = VoiceLimits(partial_every_ms=0, idle_timeout_ms=FRAME_MS * 12)
    call = await make_call(limits=limits)

    await call.talk(40)  # well past the timeout, and talking the whole time
    await call.settle()

    assert call.agent.said == []
    assert not call.session.finished.is_set()


async def test_a_call_cannot_run_forever(make_call: Any) -> None:
    limits = VoiceLimits(partial_every_ms=0, max_call_ms=FRAME_MS * 5)
    call = await make_call(limits=limits)

    await call.talk(6)
    await call.settle()

    assert call.agent.said == [TOO_LONG_GOODBYE]
    assert call.session.end_reason == "time_limit"


async def test_closing_stops_everything_in_progress(make_call: Any) -> None:
    tts = FakeTTS()
    tts.hold_after_first_word = asyncio.Event()
    call = await make_call(tts=tts)

    await call.session.close()

    assert call.session._tasks == set()


# --- Live captions ------------------------------------------------------------------


async def test_captions_arrive_while_someone_is_still_speaking(make_call: Any) -> None:
    limits = VoiceLimits(partial_every_ms=320)
    call = await make_call(stt=["hello", "hello there"], limits=limits)

    await call.talk(SPEECH_FRAMES + 12)
    await call.settle()

    assert call.transport.of_type("partial")[0]["text"] == "hello"
    assert call.agent.turns == []

    await call.quiet()
    await call.settle()

    assert call.agent.turns == ["hello there"]


async def test_a_failed_caption_does_not_matter(make_call: Any) -> None:
    limits = VoiceLimits(partial_every_ms=320)
    call = await make_call(stt=[RuntimeError("busy"), "hello"], limits=limits)

    await call.talk(SPEECH_FRAMES + 12)
    await call.settle()
    await call.quiet()
    await call.settle()

    assert call.agent.turns == ["hello"]


async def test_captions_can_be_turned_off(make_call: Any) -> None:
    call = await make_call(stt=["hello"], limits=VoiceLimits(partial_every_ms=0))

    await call.talk(SPEECH_FRAMES + 40)
    await call.settle()

    assert call.transport.of_type("partial") == []


# --- Other people talking near the microphone ----------------------------------------

UNSURE = Transcription("She just took that.", confidence=-0.86)
NEARBY = VoiceLimits(partial_every_ms=0, loudness_needs=1)


async def test_the_callers_own_voice_is_never_refused_for_being_unclear(make_call: Any) -> None:
    """From a live call: "Wednesday" and "2 PM" had to be said twice."""
    unclear = Transcription("Wednesday", confidence=-0.9)
    call = await make_call(stt=["Hello", "one", "two", unclear])

    for _ in range(4):
        await call.say_something()

    assert call.agent.turns == ["Hello", "one", "two", "Wednesday"]
    assert call.agent.said == []


async def test_one_loud_hello_does_not_make_the_rest_background(make_call: Any) -> None:
    limits = VoiceLimits(partial_every_ms=0, background_loudness=0.5)
    call = await make_call(stt=["Hello", "Thursday"], limits=limits)

    await call.talk_loudly()
    await call.say_something()

    assert call.agent.turns == ["Hello", "Thursday"]


async def test_someone_quieter_who_was_not_heard_clearly_is_ignored(make_call: Any) -> None:
    call = await make_call(stt=["Hello", UNSURE], limits=NEARBY)

    await call.talk_loudly()
    await call.say_something()

    assert call.agent.turns == ["Hello"]
    assert call.agent.said == []


async def test_a_caller_who_becomes_quiet_is_not_locked_out(make_call: Any) -> None:
    call = await make_call(stt=["Hello", UNSURE, UNSURE, UNSURE], limits=NEARBY)

    await call.talk_loudly()
    for _ in range(3):
        await call.say_something()

    assert call.agent.turns == ["Hello", UNSURE.text]


async def test_recognition_is_told_the_clinics_words_and_the_question(make_call: Any) -> None:
    call = await make_call(AgentReply(text="Which day would suit you?"), stt=["Hello", "Monday"])

    await call.say_something()
    await call.say_something()

    assert call.stt.hints == [
        f"Doctor Mehta. {GREETING}",
        "Doctor Mehta. Which day would suit you?",
    ]


async def test_a_reply_cut_off_by_someone_nearby_is_said_again(make_call: Any) -> None:
    call = await make_call(
        AgentReply(text="Hi."),
        AgentReply(text="Which day would suit you?"),
        stt=["Hi", "Hello", UNSURE],
        limits=NEARBY,
    )
    await call.talk_loudly()
    released = asyncio.Event()
    call.agent.hold_turn = released

    await call.talk_loudly()  # the agent is still thinking
    await call.talk()  # someone nearby starts talking before the reply
    released.set()
    await call.settle()
    assert "Which day would suit you?" not in call.tts.spoken
    await call.quiet()
    await call.settle()

    assert call.agent.turns == ["Hi", "Hello"]
    assert call.tts.spoken[-1] == "Which day would suit you?"
    assert call.agent.said == []


async def test_the_record_shows_how_clear_and_loud_the_caller_was(make_call: Any) -> None:
    call = await make_call(stt=[Transcription("Yes", confidence=-0.512)])

    await call.say_something()

    [metrics] = call.agent.of_type(CallEventType.VOICE_TURN)
    assert metrics["stt_confidence"] == -0.51
    assert metrics["loudness"] == 10_000
