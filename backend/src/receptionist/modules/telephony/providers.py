"""Choosing and loading the speech providers. Models are large, so nothing loads unless enabled."""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from receptionist.core.config import Settings
from receptionist.integrations.stt.base import STTProvider, VoiceActivityDetector
from receptionist.integrations.stt.groq import FallbackSTT, GroqSTT
from receptionist.integrations.stt.silero import SileroVAD, load_silero_model
from receptionist.integrations.stt.whisper import WhisperSTT
from receptionist.integrations.tts.base import TTSProvider
from receptionist.integrations.tts.piper import PiperTTS

logger = logging.getLogger(__name__)


@dataclass
class VoiceProviders:
    stt: STTProvider
    tts: TTSProvider
    new_vad: Callable[[], VoiceActivityDetector]  # voice detection keeps per-call state
    load: Callable[[], None] = field(default=lambda: None)  # blocks; safe to call twice
    # Each caption is another request. On a hosted service that's quota the turns need more.
    live_captions: bool = True


def create_voice_providers(settings: Settings) -> VoiceProviders | None:
    """None means voice is switched off, and calls are refused with a clear reason."""
    if not settings.voice_enabled:
        return None
    local = WhisperSTT(
        model=settings.stt_model, threads=settings.stt_threads, model_dir=settings.voice_model_dir
    )
    tts = PiperTTS(voice=settings.tts_voice, model_dir=settings.voice_model_dir)

    def load() -> None:
        load_silero_model()
        local.load()  # also the fallback when Groq is used, so it's always ready
        tts.load()
        logger.info("voice models ready")

    if settings.stt_provider == "groq" and settings.groq_api_key is not None:
        hosted = GroqSTT(
            base_url=settings.groq_base_url,
            api_key=settings.groq_api_key.get_secret_value(),
            model=settings.groq_stt_model,
            timeout_seconds=settings.groq_stt_timeout_seconds,
        )
        return VoiceProviders(
            stt=FallbackSTT(hosted, local),
            tts=tts,
            new_vad=SileroVAD,
            load=load,
            live_captions=False,
        )
    return VoiceProviders(stt=local, tts=tts, new_vad=SileroVAD, load=load)
