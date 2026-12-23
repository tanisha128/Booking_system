"""Choose the model provider from settings. Ollama is the default, so development stays free."""

from receptionist.core.config import Settings
from receptionist.integrations.llm.base import LLMClient
from receptionist.integrations.llm.groq import GroqClient
from receptionist.integrations.llm.ollama import OllamaClient


def create_llm_client(settings: Settings) -> LLMClient:
    """Connects lazily: the app starts fine when the model server can't be reached."""
    if settings.llm_provider == "groq" and settings.groq_api_key is not None:
        return GroqClient(
            base_url=settings.groq_base_url,
            api_key=settings.groq_api_key.get_secret_value(),
            model=settings.groq_model,
            timeout_seconds=settings.groq_timeout_seconds,
            max_rate_limit_wait_seconds=settings.groq_rate_limit_wait_seconds,
        )
    return OllamaClient(
        base_url=settings.ollama_base_url,
        model=settings.ollama_model,
        timeout_seconds=settings.llm_timeout_seconds,
    )
