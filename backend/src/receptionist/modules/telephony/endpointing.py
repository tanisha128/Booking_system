"""Finding where a caller's speech starts and ends in a stream of audio frames."""

from collections import deque
from dataclasses import dataclass

from receptionist.integrations.stt.base import FRAME_MS


@dataclass(frozen=True)
class SpeechStarted:
    pass


@dataclass(frozen=True)
class SpeechEnded:
    pcm: bytes


class Endpointer:
    """A short noise isn't speech, and a short pause isn't the end of a sentence."""

    def __init__(self, *, end_silence_ms: int, max_speech_ms: int, pre_roll_ms: int) -> None:
        self._end_silence_ms = end_silence_ms
        self._max_speech_ms = max_speech_ms
        # Detection lags the first sound, so keep a little from before it.
        self._pre_roll: deque[bytes] = deque(maxlen=max(pre_roll_ms // FRAME_MS, 1))
        self._speech = bytearray()
        self._in_speech = False
        self._voiced_ms = 0
        self._silence_ms = 0
        self._speech_ms = 0

    @property
    def in_speech(self) -> bool:
        return self._in_speech

    @property
    def speech_so_far(self) -> bytes:
        return bytes(self._speech)

    def feed(
        self, frame: bytes, *, voiced: bool, required_ms: int
    ) -> SpeechStarted | SpeechEnded | None:
        """`required_ms` is how long sound must last to count as the caller starting to speak."""
        if self._in_speech:
            return self._continue_speech(frame, voiced)
        self._pre_roll.append(frame)
        self._voiced_ms = self._voiced_ms + FRAME_MS if voiced else 0
        if self._voiced_ms < required_ms:
            return None
        self._in_speech = True
        self._speech = bytearray(b"".join(self._pre_roll))
        self._silence_ms = 0
        self._speech_ms = len(self._pre_roll) * FRAME_MS
        self._pre_roll.clear()
        return SpeechStarted()

    def _continue_speech(self, frame: bytes, voiced: bool) -> SpeechEnded | None:
        self._speech += frame
        self._speech_ms += FRAME_MS
        self._silence_ms = 0 if voiced else self._silence_ms + FRAME_MS
        finished = self._silence_ms >= self._end_silence_ms
        if not finished and self._speech_ms < self._max_speech_ms:
            return None
        ended = SpeechEnded(bytes(self._speech))
        self._speech = bytearray()
        self._in_speech = False
        self._voiced_ms = 0
        return ended
