"""Scripted speech recognition and loudness-based detection, for tests that need no models."""

import array
from collections.abc import Iterable

from receptionist.integrations.stt.base import FRAME_BYTES, Transcription

LOUD = 10_000


def loud_frame() -> bytes:
    """A frame the fake detector counts as speech."""
    return array.array("h", [LOUD] * (FRAME_BYTES // 2)).tobytes()


def quiet_frame() -> bytes:
    return bytes(FRAME_BYTES)


class ScriptedSTT:
    """Returns the given results in order, and keeps what it was asked to transcribe."""

    def __init__(self, script: Iterable[str | Transcription | Exception] = ()) -> None:
        self._script = list(script)
        self.heard: list[bytes] = []
        self.hints: list[str] = []

    async def transcribe(self, pcm: bytes, hint: str = "") -> Transcription:
        self.heard.append(pcm)
        self.hints.append(hint)
        if not self._script:
            return Transcription("")
        step = self._script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step if isinstance(step, Transcription) else Transcription(step)


class LoudnessVAD:
    """A loud frame is speech. A loud frame's probability can be lowered to test thresholds."""

    def __init__(self, loud_probability: float = 1.0) -> None:
        self.loud_probability = loud_probability

    def speech_probability(self, frame: bytes) -> float:
        samples = array.array("h")
        samples.frombytes(frame)
        return self.loud_probability if max(samples, default=0) >= LOUD else 0.0
