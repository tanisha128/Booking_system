"""The Groq adapter against a stand-in server: no network and no real key."""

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
from receptionist.integrations.llm.groq import MIN_WAIT_SECONDS, GroqClient

FAKE_KEY = "gsk_not_a_real_key"
TOOL = ToolDefinition("hold_slot", "Hold a time.", {"type": "object", "properties": {}})
CALLS_URL = "https://groq.test/openai/v1/chat/completions"


def _client(
    transport: httpx2.MockTransport,
    *,
    max_wait: float = 20,
    slept: list[float] | None = None,
) -> GroqClient:
    naps = slept if slept is not None else []

    async def sleep(seconds: float) -> None:
        naps.append(seconds)

    return GroqClient(
        base_url="https://groq.test/openai/v1",
        api_key=FAKE_KEY,
        model="test-model",
        timeout_seconds=5,
        max_rate_limit_wait_seconds=max_wait,
        transport=transport,
        sleep=sleep,
    )


def _ok(message: Mapping[str, object]) -> httpx2.Response:
    return httpx2.Response(200, json={"choices": [{"message": message}]})


def _replying(message: Mapping[str, object]) -> httpx2.MockTransport:
    return httpx2.MockTransport(lambda _: _ok(message))


async def test_sends_the_conversation_tools_settings_and_key() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return _ok({"content": "Hello"})

    await _client(httpx2.MockTransport(handler)).chat([ChatMessage("user", "Hi")], [TOOL])

    request = seen[0]
    body = json.loads(request.content)
    assert str(request.url) == CALLS_URL
    assert request.headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert body["model"] == "test-model"
    assert body["temperature"] == 0
    assert body["messages"] == [{"role": "user", "content": "Hi"}]
    assert body["tools"][0]["function"]["name"] == "hold_slot"


async def test_each_tool_result_is_paired_with_its_call() -> None:
    """Groq refuses a result that doesn't name its call, and history doesn't record ids."""
    seen: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return _ok({"content": "Done"})

    await _client(httpx2.MockTransport(handler)).chat(
        [
            ChatMessage("assistant", tool_calls=(ToolCall("first", {"a": 1}),)),
            ChatMessage("tool", '{"one":1}', tool_name="first"),
            ChatMessage("assistant", tool_calls=(ToolCall("second", {}),)),
            ChatMessage("tool", '{"two":2}', tool_name="second"),
        ],
        [],
    )

    messages = seen[0]["messages"]
    assert isinstance(messages, list)
    first_call = messages[0]["tool_calls"][0]
    second_call = messages[2]["tool_calls"][0]
    assert first_call["function"] == {"name": "first", "arguments": '{"a": 1}'}
    assert first_call["id"] != second_call["id"]
    assert messages[1]["tool_call_id"] == first_call["id"]
    assert messages[3]["tool_call_id"] == second_call["id"]


async def test_reads_a_plain_reply() -> None:
    response = await _client(_replying({"content": "  Hello!  "})).chat([], [])

    assert response.content == "Hello!"
    assert response.tool_calls == ()


async def test_reads_tool_calls_with_arguments_as_a_json_string() -> None:
    message = {"content": None, "tool_calls": [{"function": {"name": "t", "arguments": '{"a":1}'}}]}

    response = await _client(_replying(message)).chat([], [])

    assert response.content == ""
    assert response.tool_calls == (ToolCall("t", {"a": 1}),)


async def test_a_short_rate_limit_is_waited_out() -> None:
    answers = [httpx2.Response(429, headers={"retry-after": "7"}), _ok({"content": "Hello"})]
    slept: list[float] = []

    client = _client(httpx2.MockTransport(lambda _: answers.pop(0)), slept=slept)
    response = await client.chat([], [])

    assert response.content == "Hello"
    assert slept == [7]


async def test_a_long_rate_limit_counts_as_an_outage_without_waiting() -> None:
    """The daily limit: nobody on a phone call can wait that long."""
    limited = httpx2.Response(429, headers={"retry-after": "3600"})
    slept: list[float] = []

    with pytest.raises(LLMUnavailableError):
        await _client(httpx2.MockTransport(lambda _: limited), slept=slept).chat([], [])

    assert slept == []


async def test_several_short_waits_are_fine_within_the_budget() -> None:
    """Seen on the free plan: a large prompt can be told to wait more than once."""
    answers = [
        httpx2.Response(429, headers={"retry-after": "4"}),
        httpx2.Response(429, headers={"retry-after": "4"}),
        httpx2.Response(429, headers={"retry-after": "4"}),
        _ok({"content": "Hello"}),
    ]
    slept: list[float] = []

    client = _client(httpx2.MockTransport(lambda _: answers.pop(0)), max_wait=20, slept=slept)
    response = await client.chat([], [])

    assert response.content == "Hello"
    assert slept == [4, 4, 4]


async def test_it_stops_waiting_when_the_budget_runs_out() -> None:
    slept: list[float] = []
    limited = httpx2.MockTransport(lambda _: httpx2.Response(429, headers={"retry-after": "6"}))

    with pytest.raises(LLMUnavailableError):
        await _client(limited, max_wait=20, slept=slept).chat([], [])

    assert slept == [6, 6, 6]


async def test_a_retry_now_answer_cannot_spin_without_waiting() -> None:
    slept: list[float] = []
    limited = httpx2.MockTransport(lambda _: httpx2.Response(429, headers={"retry-after": "0"}))

    with pytest.raises(LLMUnavailableError):
        await _client(limited, max_wait=3, slept=slept).chat([], [])

    assert slept == [MIN_WAIT_SECONDS] * 3


async def test_a_rate_limit_with_a_strange_wait_still_waits_a_little() -> None:
    answers = [httpx2.Response(429, headers={"retry-after": "soon"}), _ok({"content": "Hello"})]
    slept: list[float] = []

    await _client(httpx2.MockTransport(lambda _: answers.pop(0)), slept=slept).chat([], [])

    assert slept == [5]


@pytest.mark.parametrize(
    "transport",
    [
        httpx2.MockTransport(lambda _: httpx2.Response(401, json={"error": {"code": "bad_key"}})),
        httpx2.MockTransport(lambda _: httpx2.Response(500, text="crashed")),
        httpx2.MockTransport(lambda _: httpx2.Response(400, json={"error": {"code": "other"}})),
        httpx2.MockTransport(lambda _: httpx2.Response(400, text="not json")),
    ],
    ids=["bad-key", "server-error", "other-bad-request", "bad-request-not-json"],
)
async def test_a_service_problem_counts_as_an_outage(transport: httpx2.MockTransport) -> None:
    with pytest.raises(LLMUnavailableError):
        await _client(transport).chat([], [])


async def test_an_unreachable_server_counts_as_an_outage() -> None:
    def refuse(_: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused")

    with pytest.raises(LLMUnavailableError):
        await _client(httpx2.MockTransport(refuse)).chat([], [])


@pytest.mark.parametrize(
    "transport",
    [
        httpx2.MockTransport(
            lambda _: httpx2.Response(400, json={"error": {"code": "tool_use_failed"}})
        ),
        httpx2.MockTransport(lambda _: httpx2.Response(200, text="not json")),
        httpx2.MockTransport(lambda _: httpx2.Response(200, json={"choices": []})),
        httpx2.MockTransport(lambda _: httpx2.Response(200, json={"unexpected": True})),
        _replying({"tool_calls": [{"function": {"name": "t", "arguments": "not json"}}]}),
    ],
    ids=["bad-tool-call", "not-json", "no-choices", "wrong-shape", "bad-arguments"],
)
async def test_a_bad_answer_is_a_model_error_not_an_outage(
    transport: httpx2.MockTransport,
) -> None:
    with pytest.raises(LLMError) as caught:
        await _client(transport).chat([], [])

    assert not isinstance(caught.value, LLMUnavailableError)


async def test_a_tool_result_with_no_call_is_a_model_error() -> None:
    with pytest.raises(LLMError):
        await _client(_replying({"content": "Hi"})).chat(
            [ChatMessage("tool", "{}", tool_name="t")], []
        )


@pytest.mark.parametrize(
    "transport",
    [
        httpx2.MockTransport(lambda _: httpx2.Response(401, text=f"bad key {FAKE_KEY}")),
        httpx2.MockTransport(lambda _: httpx2.Response(200, text=f"not json {FAKE_KEY}")),
    ],
    ids=["outage", "model-error"],
)
async def test_errors_never_repeat_the_key(transport: httpx2.MockTransport) -> None:
    """Error text is saved in the call log, which staff can read."""
    with pytest.raises(LLMError) as caught:
        await _client(transport).chat([], [])

    assert FAKE_KEY not in str(caught.value)
    assert FAKE_KEY not in repr(caught.value)
