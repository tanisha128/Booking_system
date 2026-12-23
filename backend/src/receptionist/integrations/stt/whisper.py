"""Speech recognition with local Whisper: free, and the audio never leaves the machine."""

import asyncio
import threading
from typing import Any

from receptionist.integrations.stt.base import Transcription


class WhisperSTT:
    def __init__(self, *, model: str, threads: int, model_dir: str) -> None:
        self._name = model
        self._threads = threads
        self._model_dir = model_dir
        self._model: Any = None
        self._load_lock = threading.Lock()
        self._one_at_a_time = asyncio.Lock()  # together they'd only slow each other down

    def load(self) -> None:
        """Downloads the model on first use, so this can take a while. Blocks."""
        from faster_whisper import WhisperModel  # optional and slow to import

        with self._load_lock:
            if self._model is None:
                self._model = WhisperModel(
                    self._name,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=self._threads,
                    download_root=self._model_dir,
                )

    async def transcribe(self, pcm: bytes, hint: str = "") -> Transcription:
        async with self._one_at_a_time:
            return await asyncio.to_thread(self._transcribe, pcm, hint)

    def _transcribe(self, pcm: bytes, hint: str) -> Transcription:
        import numpy as np

        self.load()
        audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        # Raw samples, not a file: faster-whisper's file decoder breaks on newer PyAV versions.
        segments, _ = self._model.transcribe(
            audio,
            beam_size=1,
            language="en",
            vad_filter=False,  # the session has already found where the speech is
            condition_on_previous_text=False,
            initial_prompt=hint or None,
        )
        found = list(segments)
        return Transcription(
            text=" ".join(segment.text.strip() for segment in found).strip(),
            confidence=min((segment.avg_logprob for segment in found), default=0.0),
            no_speech_probability=min((segment.no_speech_prob for segment in found), default=1.0),
            provider="local",
        )
