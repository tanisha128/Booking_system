"""The STTProvider interface, and the audio format the whole voice layer uses."""

from dataclasses import dataclass
from typing import Protocol

# Mic audio: 16-bit little-endian mono PCM, which is what speech models expect.
SAMPLE_RATE = 16_000
FRAME_SAMPLES = 512  # the frame size the voice detector works in
FRAME_BYTES = FRAME_SAMPLES * 2
FRAME_MS = FRAME_SAMPLES * 1000 // SAMPLE_RATE

# Whisper's own confidence in its words (average log probability; 0 is certain). Below this it
# is unsure, which says little by itself: a real caller's clear answers scored -0.13 to -0.90,
# and people talking in the background about -0.86. Never drop speech for this reason alone.
MIN_CONFIDENCE = -0.75


@dataclass(frozen=True)
class Transcription:
    text: str
    no_speech_probability: float = 0.0  # high means it may have invented words from noise
    provider: str = ""  # which one answered, for the latency record
    confidence: float = 0.0  # see MIN_CONFIDENCE


class STTProvider(Protocol):
    async def transcribe(self, pcm: bytes, hint: str = "") -> Transcription:
        """Turn one stretch of speech into text. Raises if it cannot.

        `hint` is text the caller's words are likely to resemble, such as names they may say.
        """
        ...


class VoiceActivityDetector(Protocol):
    """Holds per-call state, so each call needs its own."""

    def speech_probability(self, frame: bytes) -> float:
        """How likely this frame of FRAME_BYTES is to be speech, from 0 to 1."""
        ...
