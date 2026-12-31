"""LLMClient backed by Groq's hosted models. Needs an API key; the free plan has limits.

Conversations leave this machine, so use made-up data unless a clinic has agreed otherwise.
"""

import asyncio
import json
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import httpx2

from receptionist.integrations.llm.base import (
    ChatMessage,
    ChatResponse,
    LLMBadToolCallError,
    LLMError,
    LLMUnavailableError,
    ToolDefinition,
    parse_tool_call,
    tool_payload,
)

DEFAULT_RETRY_AFTER_SECONDS = 5.0
MIN_WAIT_SECONDS = 1.0  # so a "retry now" answer can't use up the budget in a tight loop
MAX_REPLY_TOKENS = 1024  # replies are one or two sentences; this also limits the free quota used


def _messages_payload(messages: Sequence[ChatMessage]) -> list[dict[str, Any]]:
    """Groq pairs each tool result with its call by id. Ours are paired by position instead."""
    payload: list[dict[str, Any]] = []
    waiting: deque[str] = deque()
    for index, message in enumerate(messages):
        entry: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.tool_calls:
            ids = [f"call_{index}_{number}" for number in range(len(message.tool_calls))]
            waiting.extend(ids)
            entry["tool_calls"] = [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
                }
                for call_id, call in zip(ids, message.tool_calls, strict=True)
            ]
        if message.role == "tool":
            entry["tool_call_id"] = waiting.popleft()
        payload.append(entry)
    return payload


def _retry_after(response: httpx2.Response) -> float:
    try:
        wait = float(response.headers.get("retry-after", DEFAULT_RETRY_AFTER_SECONDS))
    except ValueError:
        return DEFAULT_RETRY_AFTER_SECONDS
    return max(wait, MIN_WAIT_SECONDS)


def _is_bad_tool_call(response: httpx2.Response) -> bool:
    """Groq rejects a tool call the model got wrong: that's the model's mistake, not an outage."""
    if response.status_code != httpx2.codes.BAD_REQUEST:
        return False
    try:
        return bool(response.json()["error"]["code"] == "tool_use_failed")
    except (KeyError, TypeError, ValueError):
        return False


class GroqClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float,
        max_rate_limit_wait_seconds: float,
        transport: httpx2.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._model = model
        self._max_wait = max_rate_limit_wait_seconds
        self._sleep = sleep
        self._client = httpx2.AsyncClient(
            base_url=base_url,
            timeout=timeout_seconds,
            transport=transport,
            headers={"Authorization": f"Bearer {api_key}"},
        )

    async def chat(
        self, messages: Sequence[ChatMessage], tools: Sequence[ToolDefinition]
    ) -> ChatResponse:
        try:
            body = {
                "model": self._model,
                "temperature": 0,
                "seed": 1,
                "max_completion_tokens": MAX_REPLY_TOKENS,
                "messages": _messages_payload(messages),
                "tools": [tool_payload(tool) for tool in tools],
            }
            response = await self._post_within_limits(body)
            if _is_bad_tool_call(response):
                raise LLMBadToolCallError("The model produced an invalid tool call.")
            response.raise_for_status()
            message = response.json()["choices"][0]["message"]
            calls = tuple(parse_tool_call(raw) for raw in message.get("tool_calls") or ())
            return ChatResponse(content=(message.get("content") or "").strip(), tool_calls=calls)
        except httpx2.HTTPStatusError as exc:
            # Only the status: the request holds the key and the response may echo the caller.
            raise LLMUnavailableError(f"Groq returned {exc.response.status_code}.") from exc
        except httpx2.HTTPError as exc:
            raise LLMUnavailableError(f"Groq could not be reached: {type(exc).__name__}.") from exc
        except (IndexError, KeyError, TypeError, ValueError) as exc:
            raise LLMError(f"Groq sent an unexpected answer: {type(exc).__name__}.") from exc

    async def _post_within_limits(self, body: dict[str, Any]) -> httpx2.Response:
        """Wait out a short rate limit. A long one, like the daily limit, counts as an outage.

        The budget is for the whole request, because a large prompt can be told to wait again.
        """
        waited = 0.0
        while True:
            response = await self._client.post("/chat/completions", json=body)
            if response.status_code != httpx2.codes.TOO_MANY_REQUESTS:
                return response
            wait = _retry_after(response)
            if waited + wait > self._max_wait:
                return response
            await self._sleep(wait)
            waited += wait

    async def aclose(self) -> None:
        await self._client.aclose()
