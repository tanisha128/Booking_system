"""The LLMClient interface. The agent depends on this, never on a specific provider."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

Role = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ChatMessage:
    role: Role
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_name: str | None = None  # for role="tool": which tool this result came from


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema


@dataclass(frozen=True)
class ChatResponse:
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()


class LLMError(Exception):
    """The model could not answer: unreachable, timed out, or returned nonsense."""


class LLMBadToolCallError(LLMError):
    """The model wrote a tool call that can't be read. Asking again usually works."""


class LLMUnavailableError(LLMError):
    """The service itself failed, or a limit ran out. It says nothing about the model's ability."""


def tool_payload(tool: ToolDefinition) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        },
    }


def parse_tool_call(raw: dict[str, Any]) -> ToolCall:
    function = raw["function"]
    arguments = function.get("arguments") or {}
    if isinstance(arguments, str):  # some models return the arguments as a JSON string
        arguments = json.loads(arguments)
    if not isinstance(arguments, dict):
        raise TypeError("tool arguments must be an object")
    return ToolCall(name=str(function["name"]), arguments=arguments)


class LLMClient(Protocol):
    async def chat(
        self, messages: Sequence[ChatMessage], tools: Sequence[ToolDefinition]
    ) -> ChatResponse:
        """Answer the conversation so far. Raises LLMError if it cannot."""
        ...

    async def aclose(self) -> None: ...
