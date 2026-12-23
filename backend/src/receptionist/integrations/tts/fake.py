"""Speech output for tests: quiet audio of a predictable length, and no model."""

import asyncio
from collections.abc import AsyncIterator

SAMPLE_RATE = 8_000
BYTES_PER_SECOND = SAMPLE_RATE * 2


class FakeTTS:
    """Half a second of audio per word. Can be held mid-sentence, or told to fail."""

    def __init__(self, *, fail_with: Exception | None = None) -> None:
        self.spoken: list[str] = []
        self.hold_after_first_word: asyncio.Event | None = None
        self._fail_with = fail_with

    @property
    def sample_rate(self) -> int:
        return SAMPLE_RATE

    async def synthesize(self, text: str) -> AsyncIterator[bytes]:
        self.spoken.append(text)
        if self._fail_with is not None:
            raise self._fail_with
        for index, _ in enumerate(text.split()):
            yield bytes(BYTES_PER_SECOND // 2)
            if index == 0 and self.hold_after_first_word is not None:
                await self.hold_after_first_word.wait()
            await asyncio.sleep(0)
