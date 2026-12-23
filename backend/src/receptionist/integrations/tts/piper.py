"""Speech output with local Piper: free, and many times faster than real time on a CPU."""

import asyncio
import re
import threading
import urllib.request
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

_VOICES_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
_VOICE_NAME = re.compile(r"^(?P<lang>[a-z]{2})_[A-Z]{2}-[a-z0-9_]+-(?:x_low|low|medium|high)$")


def _voice_url(voice: str, filename: str) -> str:
    """en_US-lessac-medium lives at en/en_US/lessac/medium/."""
    match = _VOICE_NAME.fullmatch(voice)
    if match is None:
        raise ValueError(f"Not a Piper voice name: {voice}")
    locale, name, quality = voice.split("-")
    return f"{_VOICES_URL}/{match['lang']}/{locale}/{name}/{quality}/{filename}"


def _download_voice(voice: str, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for filename in (f"{voice}.onnx", f"{voice}.onnx.json"):
        target = folder / filename
        if not target.exists():
            partial = target.with_suffix(target.suffix + ".part")
            # The URL is built from a fixed https address and a validated name.
            urllib.request.urlretrieve(_voice_url(voice, filename), partial)  # noqa: S310
            partial.replace(target)
    return folder / f"{voice}.onnx"


class PiperTTS:
    def __init__(self, *, voice: str, model_dir: str) -> None:
        self._voice_name = voice
        self._model_dir = Path(model_dir)
        self._voice: Any = None
        self._load_lock = threading.Lock()

    def load(self) -> None:
        """Downloads the voice on first use, so this can take a while. Blocks."""
        from piper import PiperVoice  # optional and slow to import

        with self._load_lock:
            if self._voice is None:
                path = _download_voice(self._voice_name, self._model_dir)
                self._voice = PiperVoice.load(str(path))

    @property
    def sample_rate(self) -> int:
        self.load()
        return int(self._voice.config.sample_rate)

    async def synthesize(self, text: str) -> AsyncIterator[bytes]:
        """One chunk per sentence, each made only when needed, so an interruption saves work."""
        await asyncio.to_thread(self.load)
        chunks = iter(self._voice.synthesize(text))
        while (chunk := await asyncio.to_thread(next, chunks, None)) is not None:
            yield chunk.audio_int16_bytes
