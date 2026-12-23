"""The TTSProvider interface."""

from collections.abc import AsyncIterator
from typing import Protocol


class TTSProvider(Protocol):
    @property
    def sample_rate(self) -> int:
        """Samples per second of the audio this produces."""
        ...

    def synthesize(self, text: str) -> AsyncIterator[bytes]:
        """Stream 16-bit little-endian mono PCM, starting before all of it is ready."""
        ...
