"""The Ollama adapter against a stand-in server: no model needed."""

import json
from collections.abc import Mapping

import httpx2
import pytest

from receptionist.integrations.llm.base import (
    ChatMessage,
    LLMError,
    LLMUnavailableError,
    ToolCall,
    ToolDefinition,
)
from receptionist.integrations.llm.ollama import OllamaClient

TOOL = ToolDefinition("hold_slot", "Hold a time.", {"type": "object", "properties": {}})


def _client(handler: httpx2.MockTransport) -> OllamaClient:
    return OllamaClient(
        base_url="http://ollama.test", model="test-model", timeout_seconds=5, transport=handler
    )


def _replying(message: Mapping[str, object]) -> httpx2.MockTransport:
    return httpx2.MockTransport(lambda _: httpx2.Response(200, json={"message": message}))


async def test_sends_the_conversation_tools_and_settings() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return httpx2.Response(200, json={"message": {"content": "Hello"}})

    client = _client(httpx2.MockTransport(handler))
    await client.chat(
        [
            ChatMessage("system", "Be brief."),
            ChatMessage("assistant", tool_calls=(ToolCall("hold_slot", {"a": 1}),)),
            ChatMessage("tool", "{}", tool_name="hold_slot"),
        ],
        [TOOL],
    )

    body = seen[0]
    assert body["model"] == "test-model"
    assert body["stream"] is False
    assert body["think"] is False
    assert body["messages"] == [
        {"role": "system", "content": "Be brief."},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"function": {"name": "hold_slot", "arguments": {"a": 1}}}],
        },
        {"role": "tool", "content": "{}", "tool_name": "hold_slot"},
    ]
    assert body["tools"][0]["function"]["name"] == "hold_slot"  # type: ignore[index]


async def test_reads_a_plain_reply() -> None:
    response = await _client(_replying({"content": "  Hello!  "})).chat([], [])

    assert response.content == "Hello!"
    assert response.tool_calls == ()


async def test_reads_tool_calls() -> None:
    message = {"content": "", "tool_calls": [{"function": {"name": "t", "arguments": {"a": 1}}}]}

    response = await _client(_replying(message)).chat([], [])

    assert response.tool_calls == (ToolCall("t", {"a": 1}),)


async def test_accepts_arguments_sent_as_a_json_string() -> None:
    message = {"tool_calls": [{"function": {"name": "t", "arguments": '{"a": 1}'}}]}

    response = await _client(_replying(message)).chat([], [])

    assert response.tool_calls[0].arguments == {"a": 1}


@pytest.mark.parametrize(
    "transport",
    [
        httpx2.MockTransport(lambda _: httpx2.Response(500, text="model crashed")),
        httpx2.MockTransport(lambda _: httpx2.Response(200, text="not json")),
        httpx2.MockTransport(lambda _: httpx2.Response(200, json={"unexpected": True})),
        _replying({"tool_calls": [{"function": {"name": "t", "arguments": "not json"}}]}),
        _replying({"tool_calls": [{"nonsense": True}]}),
    ],
    ids=["server-error", "not-json", "wrong-shape", "bad-arguments", "bad-tool-call"],
)
async def test_any_bad_answer_becomes_an_llm_error(transport: httpx2.MockTransport) -> None:
    with pytest.raises(LLMError):
        await _client(transport).chat([], [])


async def test_an_unreachable_server_counts_as_an_outage() -> None:
    """Ollama being off says nothing about the model, so it mustn't lower its score."""

    def refuse(_: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused")

    with pytest.raises(LLMUnavailableError):
        await _client(httpx2.MockTransport(refuse)).chat([], [])


async def test_a_server_error_counts_as_an_outage() -> None:
    crashed = httpx2.MockTransport(lambda _: httpx2.Response(500, text="model crashed"))

    with pytest.raises(LLMUnavailableError):
        await _client(crashed).chat([], [])


async def test_a_nonsense_answer_is_a_model_error_not_an_outage() -> None:
    nonsense = httpx2.MockTransport(lambda _: httpx2.Response(200, json={"unexpected": True}))

    with pytest.raises(LLMError) as caught:
        await _client(nonsense).chat([], [])

    assert not isinstance(caught.value, LLMUnavailableError)
