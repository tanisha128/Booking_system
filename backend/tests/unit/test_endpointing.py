from receptionist.integrations.stt.base import FRAME_BYTES, FRAME_MS
from receptionist.modules.telephony.endpointing import Endpointer, SpeechEnded, SpeechStarted

REQUIRED_MS = FRAME_MS * 3
END_SILENCE_FRAMES = 4
MAX_SPEECH_MS = FRAME_MS * 20
PRE_ROLL_FRAMES = 2


def _endpointer() -> Endpointer:
    return Endpointer(
        end_silence_ms=FRAME_MS * END_SILENCE_FRAMES,
        max_speech_ms=MAX_SPEECH_MS,
        pre_roll_ms=FRAME_MS * PRE_ROLL_FRAMES,
    )


def _frame(mark: int = 1) -> bytes:
    return bytes([mark]) * FRAME_BYTES


def _feed(
    endpointer: Endpointer, frames: int, *, voiced: bool, required_ms: int = REQUIRED_MS
) -> list[SpeechStarted | SpeechEnded]:
    events = [
        endpointer.feed(_frame(), voiced=voiced, required_ms=required_ms) for _ in range(frames)
    ]
    return [event for event in events if event is not None]


def test_silence_is_not_speech() -> None:
    assert _feed(_endpointer(), 50, voiced=False) == []


def test_speech_starts_only_after_lasting_long_enough() -> None:
    endpointer = _endpointer()

    assert _feed(endpointer, 2, voiced=True) == []
    assert not endpointer.in_speech
    assert _feed(endpointer, 1, voiced=True) == [SpeechStarted()]
    assert endpointer.in_speech


def test_a_short_noise_does_not_count() -> None:
    endpointer = _endpointer()

    _feed(endpointer, 2, voiced=True)
    _feed(endpointer, 1, voiced=False)

    assert _feed(endpointer, 2, voiced=True) == []
    assert not endpointer.in_speech


def test_the_length_required_can_change_between_calls() -> None:
    """Being stricter while the agent talks is how its own voice is kept from counting."""
    endpointer = _endpointer()

    assert _feed(endpointer, 5, voiced=True, required_ms=FRAME_MS * 6) == []
    assert _feed(endpointer, 1, voiced=True, required_ms=FRAME_MS * 6) == [SpeechStarted()]


def test_speech_ends_after_enough_silence() -> None:
    endpointer = _endpointer()
    _feed(endpointer, 3, voiced=True)

    assert _feed(endpointer, END_SILENCE_FRAMES - 1, voiced=False) == []
    events = _feed(endpointer, 1, voiced=False)

    assert isinstance(events[0], SpeechEnded)
    assert not endpointer.in_speech


def test_a_short_pause_does_not_end_the_sentence() -> None:
    endpointer = _endpointer()
    _feed(endpointer, 3, voiced=True)

    _feed(endpointer, END_SILENCE_FRAMES - 1, voiced=False)
    _feed(endpointer, 1, voiced=True)

    assert _feed(endpointer, END_SILENCE_FRAMES - 1, voiced=False) == []
    assert endpointer.in_speech


def test_the_sound_just_before_detection_is_kept() -> None:
    """Without this, the start of the first word would be lost."""
    endpointer = _endpointer()
    endpointer.feed(_frame(9), voiced=False, required_ms=REQUIRED_MS)
    endpointer.feed(_frame(8), voiced=True, required_ms=REQUIRED_MS)
    endpointer.feed(_frame(7), voiced=True, required_ms=REQUIRED_MS)
    endpointer.feed(_frame(6), voiced=True, required_ms=REQUIRED_MS)

    kept = endpointer.speech_so_far

    assert kept == _frame(7) + _frame(6)


def test_the_whole_utterance_comes_back() -> None:
    endpointer = _endpointer()
    _feed(endpointer, 3, voiced=True)
    _feed(endpointer, 5, voiced=True)

    [ended] = _feed(endpointer, END_SILENCE_FRAMES, voiced=False)

    assert isinstance(ended, SpeechEnded)
    assert len(ended.pcm) == FRAME_BYTES * (PRE_ROLL_FRAMES + 5 + END_SILENCE_FRAMES)


def test_someone_who_never_pauses_is_still_answered() -> None:
    endpointer = _endpointer()

    events = _feed(endpointer, 60, voiced=True)

    assert any(isinstance(event, SpeechEnded) for event in events)


def test_it_is_ready_for_the_next_sentence() -> None:
    endpointer = _endpointer()
    _feed(endpointer, 3, voiced=True)
    _feed(endpointer, END_SILENCE_FRAMES, voiced=False)

    assert _feed(endpointer, 3, voiced=True) == [SpeechStarted()]
