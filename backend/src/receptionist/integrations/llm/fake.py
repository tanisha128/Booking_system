"""A scripted LLMClient, so tests are fast, repeatable and need no model."""

from collections.abc import Iterable, Sequence

from receptionist.integrations.llm.base import (
    ChatMessage,
    ChatResponse,
    LLMError,
    ToolCall,
    ToolDefinition,
)


def tool_call(name: str, /, **arguments: object) -> ChatResponse:
    return ChatResponse(tool_calls=(ToolCall(name, dict(arguments)),))


def say(text: str) -> ChatResponse:
    return ChatResponse(content=text)


class ScriptedLLM:
    """Returns the given responses in order. An exception in the script is raised instead."""

    def __init__(self, script: Iterable[ChatResponse | LLMError] = ()) -> None:
        self._script = list(script)
        self.requests: list[list[ChatMessage]] = []
        self.tools_offered: list[ToolDefinition] = []

    async def chat(
        self, messages: Sequence[ChatMessage], tools: Sequence[ToolDefinition]
    ) -> ChatResponse:
        self.requests.append(list(messages))
        self.tools_offered = list(tools)
        if not self._script:
            raise LLMError("the script ran out of responses")
        next_step = self._script.pop(0)
        if isinstance(next_step, LLMError):
            raise next_step
        return next_step

    async def aclose(self) -> None:
        return None
