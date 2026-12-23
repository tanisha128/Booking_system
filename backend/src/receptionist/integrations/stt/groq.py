"""Speech recognition on Groq's hosted Whisper: far more accurate than the small local model.

The caller's voice leaves this machine, so use it only where callers have agreed to that, and
with made-up details in a demo. If Groq can't answer, FallbackSTT uses the local model.
"""

import io
import logging
import wave

import httpx2

from receptionist.integrations.stt.base import SAMPLE_RATE, STTProvider, Transcription

logger = logging.getLogger(__name__)

MAX_HINT_CHARACTERS = 800  # Groq refuses a prompt over 896


def _wav(pcm: bytes) -> bytes:
    """The API takes an audio file, so wrap the raw samples in the simplest one."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(SAMPLE_RATE)
        audio.writeframes(pcm)
    return buffer.getvalue()


class GroqSTT:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._model = model
        self._client = httpx2.AsyncClient(
            base_url=base_url,
            timeout=timeout_seconds,
            transport=transport,
            headers={"Authorization": f"Bearer {api_key}"},
        )

    async def transcribe(self, pcm: bytes, hint: str = "") -> Transcription:
        """Raises at once on any problem, even a rate limit: a caller is waiting."""
        try:
            response = await self._client.post(
                "/audio/transcriptions",
                data={
                    "model": self._model,
                    "language": "en",
                    "response_format": "verbose_json",
                    "temperature": "0",
                    **({"prompt": hint[:MAX_HINT_CHARACTERS]} if hint else {}),
                },
                files={"file": ("speech.wav", _wav(pcm), "audio/wav")},
            )
            response.raise_for_status()
            body = response.json()
            text = str(body["text"]).strip()
            segments = body.get("segments") or []
            confidence = min((float(s.get("avg_logprob", 0)) for s in segments), default=0.0)
        except httpx2.HTTPStatusError as exc:
            # Only the status: the request holds the key.
            raise RuntimeError(
                f"Groq speech recognition returned {exc.response.status_code}."
            ) from exc
        except httpx2.HTTPError as exc:
            raise RuntimeError(f"Groq speech recognition failed: {type(exc).__name__}.") from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(f"Groq sent an unexpected answer: {type(exc).__name__}.") from exc
        default = 0.0 if text else 1.0
        no_speech = min((float(s.get("no_speech_prob", 0.0)) for s in segments), default=default)
        return Transcription(
            text=text, no_speech_probability=no_speech, provider="groq", confidence=confidence
        )

    async def aclose(self) -> None:
        await self._client.aclose()


class FallbackSTT:
    """Uses the second provider whenever the first fails, so a call never stops for that."""

    def __init__(self, primary: STTProvider, fallback: STTProvider) -> None:
        self._primary = primary
        self._fallback = fallback

    async def transcribe(self, pcm: bytes, hint: str = "") -> Transcription:
        try:
            return await self._primary.transcribe(pcm, hint)
        except Exception:
            logger.warning("hosted speech recognition failed; using the local model", exc_info=True)
            return await self._fallback.transcribe(pcm, hint)
