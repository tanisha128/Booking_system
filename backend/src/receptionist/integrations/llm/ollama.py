"""LLMClient backed by a local Ollama server. Free to run; speed depends on the machine."""

from collections.abc import Sequence
from typing import Any

import httpx2

from receptionist.integrations.llm.base import (
    ChatMessage,
    ChatResponse,
    LLMError,
    LLMUnavailableError,
    ToolDefinition,
    parse_tool_call,
    tool_payload,
)


def _message_payload(message: ChatMessage) -> dict[str, Any]:
    payload: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        payload["tool_calls"] = [
            {"function": {"name": call.name, "arguments": call.arguments}}
            for call in message.tool_calls
        ]
    if message.tool_name:
        payload["tool_name"] = message.tool_name
    return payload


class OllamaClient:
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_seconds: float,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._model = model
        self._client = httpx2.AsyncClient(
            base_url=base_url, timeout=timeout_seconds, transport=transport
        )

    async def chat(
        self, messages: Sequence[ChatMessage], tools: Sequence[ToolDefinition]
    ) -> ChatResponse:
        body = {
            "model": self._model,
            "stream": False,
            "think": False,  # reasoning aloud costs seconds per reply on a CPU
            "keep_alive": "30m",  # reloading the model takes far longer than a reply
            "options": {"temperature": 0, "seed": 1, "num_ctx": 4096},
            "messages": [_message_payload(message) for message in messages],
            "tools": [tool_payload(tool) for tool in tools],
        }
        try:
            response = await self._client.post("/api/chat", json=body)
            response.raise_for_status()
            message = response.json()["message"]
            calls = tuple(parse_tool_call(raw) for raw in message.get("tool_calls") or ())
            return ChatResponse(content=(message.get("content") or "").strip(), tool_calls=calls)
        except httpx2.HTTPError as exc:
            raise LLMUnavailableError(f"Ollama request failed: {exc!r}") from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise LLMError(f"Ollama sent an unexpected answer: {exc!r}") from exc

    async def aclose(self) -> None:
        await self._client.aclose()
