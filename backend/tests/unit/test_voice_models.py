"""The real speech models. Skipped unless asked for, because they download a few hundred MB.

Run with: RUN_VOICE_MODELS=1 pytest -m voice
"""

import os

import pytest

from receptionist.integrations.stt.base import FRAME_BYTES, SAMPLE_RATE
from receptionist.integrations.stt.silero import SileroVAD
from receptionist.integrations.stt.whisper import WhisperSTT
from receptionist.integrations.tts.piper import PiperTTS

pytestmark = [
    pytest.mark.voice,
    pytest.mark.timeout(600),
    pytest.mark.filterwarnings("ignore"),
    pytest.mark.skipif(
        not os.environ.get("RUN_VOICE_MODELS"), reason="set RUN_VOICE_MODELS=1 to run"
    ),
]

MODEL_DIR = ".voice_models"
SENTENCE = "I would like to book a consultation tomorrow at ten in the morning."


async def _speech_at_16khz(text: str) -> bytes:
    import numpy as np

    tts = PiperTTS(voice="en_US-lessac-medium", model_dir=MODEL_DIR)
    audio = b"".join([chunk async for chunk in tts.synthesize(text)])
    samples = np.frombuffer(audio, dtype=np.int16).astype(np.float32)
    count = int(len(samples) * SAMPLE_RATE / tts.sample_rate)
    resampled = np.interp(np.linspace(0, len(samples) - 1, count), np.arange(len(samples)), samples)
    return resampled.astype(np.int16).tobytes()


async def test_piper_makes_speech_of_a_sensible_length() -> None:
    pcm = await _speech_at_16khz(SENTENCE)

    assert 2 < len(pcm) / 2 / SAMPLE_RATE < 10


async def test_whisper_understands_piper() -> None:
    pcm = await _speech_at_16khz(SENTENCE)
    stt = WhisperSTT(model="base.en", threads=4, model_dir=MODEL_DIR)

    result = await stt.transcribe(pcm)

    words = result.text.lower()
    assert "consultation" in words
    assert "tomorrow" in words
    assert result.no_speech_probability < 0.6


async def test_silero_tells_speech_from_silence() -> None:
    pcm = await _speech_at_16khz(SENTENCE)
    vad = SileroVAD()

    silence = [vad.speech_probability(bytes(FRAME_BYTES)) for _ in range(30)]
    speech = [
        vad.speech_probability(pcm[start : start + FRAME_BYTES])
        for start in range(0, len(pcm) - FRAME_BYTES, FRAME_BYTES)
    ]

    assert max(silence) < 0.2
    assert sum(probability > 0.5 for probability in speech) / len(speech) > 0.5


def test_a_bad_voice_name_is_refused() -> None:
    tts = PiperTTS(voice="../../etc/passwd", model_dir=MODEL_DIR)

    with pytest.raises(ValueError, match="Not a Piper voice name"):
        tts.load()
