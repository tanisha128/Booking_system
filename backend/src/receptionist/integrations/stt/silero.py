"""Voice detection with Silero, which comes with faster-whisper and takes under 1ms per frame."""

from typing import Any

from receptionist.integrations.stt.base import FRAME_SAMPLES

WINDOW_SAMPLES = FRAME_SAMPLES * 8  # about 256ms: a single frame alone gives noisy answers


def load_silero_model() -> Any:
    """Blocks. The library keeps one copy, which every call can share."""
    from faster_whisper.vad import get_vad_model  # optional and slow to import

    return get_vad_model()


class SileroVAD:
    def __init__(self) -> None:
        import numpy as np

        self._np = np
        self._model = load_silero_model()
        self._window = np.zeros(WINDOW_SAMPLES, dtype=np.float32)

    def speech_probability(self, frame: bytes) -> float:
        np = self._np
        samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32) / 32768.0
        self._window = np.concatenate((self._window[len(samples) :], samples))
        return float(np.asarray(self._model(self._window)).reshape(-1)[-1])
