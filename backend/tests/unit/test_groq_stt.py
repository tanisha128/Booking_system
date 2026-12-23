"""Groq speech recognition against a stand-in server: no network and no real key."""

import io
import wave

import httpx2
import pytest

from receptionist.integrations.stt.base import SAMPLE_RATE, Transcription
from receptionist.integrations.stt.fake import ScriptedSTT
from receptionist.integrations.stt.groq import FallbackSTT, GroqSTT

FAKE_KEY = "gsk_not_a_real_key"
PCM = bytes(range(256)) * 32


def _client(transport: httpx2.MockTransport) -> GroqSTT:
    return GroqSTT(
        base_url="https://groq.test/openai/v1",
        api_key=FAKE_KEY,
        model="whisper-large-v3-turbo",
        timeout_seconds=5,
        transport=transport,
    )


def _answering(body: object, status: int = 200) -> httpx2.MockTransport:
    return httpx2.MockTransport(lambda _: httpx2.Response(status, json=body))


async def test_sends_the_audio_as_a_proper_file_with_the_key() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"text": "hello", "segments": []})

    await _client(httpx2.MockTransport(handler)).transcribe(PCM)

    request = seen[0]
    body = request.read()
    assert str(request.url) == "https://groq.test/openai/v1/audio/transcriptions"
    assert request.headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert b'name="model"' in body
    assert b"whisper-large-v3-turbo" in body
    assert b"verbose_json" in body
    start = body.index(b"RIFF")
    with wave.open(io.BytesIO(body[start:]), "rb") as audio:
        assert audio.getframerate() == SAMPLE_RATE
        assert audio.getnchannels() == 1
        assert audio.getsampwidth() == 2
        assert audio.readframes(audio.getnframes()) == PCM


async def test_reads_the_text_and_how_sure_it_is_that_it_was_speech() -> None:
    body = {
        "text": "  Book me in at ten.  ",
        "segments": [{"no_speech_prob": 0.2}, {"no_speech_prob": 0.05}],
    }

    result = await _client(_answering(body)).transcribe(PCM)

    assert result == Transcription(
        "Book me in at ten.", no_speech_probability=0.05, provider="groq"
    )


async def test_silence_comes_back_as_not_speech() -> None:
    result = await _client(_answering({"text": "", "segments": []})).transcribe(PCM)

    assert result.text == ""
    assert result.no_speech_probability == 1.0


@pytest.mark.parametrize(
    "transport",
    [
        _answering({"error": {"code": "rate_limit_exceeded"}}, status=429),
        _answering({"error": {"code": "invalid_api_key"}}, status=401),
        _answering({"unexpected": True}),
        httpx2.MockTransport(lambda _: httpx2.Response(200, text="not json")),
    ],
    ids=["rate-limited", "bad-key", "wrong-shape", "not-json"],
)
async def test_any_problem_raises_at_once(transport: httpx2.MockTransport) -> None:
    """Even a rate limit: the caller is waiting, and the local model can answer instead."""
    with pytest.raises(RuntimeError) as caught:
        await _client(transport).transcribe(PCM)

    assert FAKE_KEY not in str(caught.value)


async def test_an_unreachable_server_raises() -> None:
    def refuse(_: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused")

    with pytest.raises(RuntimeError):
        await _client(httpx2.MockTransport(refuse)).transcribe(PCM)


async def test_the_local_model_takes_over_when_groq_fails() -> None:
    failing = ScriptedSTT([RuntimeError("limit reached")])
    local = ScriptedSTT([Transcription("hello", provider="local")])

    result = await FallbackSTT(failing, local).transcribe(PCM)

    assert result.text == "hello"
    assert result.provider == "local"
    assert local.heard == [PCM]


async def test_the_local_model_is_not_used_when_groq_works() -> None:
    local = ScriptedSTT(["should not be used"])

    result = await FallbackSTT(ScriptedSTT(["from groq"]), local).transcribe(PCM)

    assert result.text == "from groq"
    assert local.heard == []


async def test_the_hint_is_sent_and_kept_within_groqs_limit() -> None:
    seen: list[bytes] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.read())
        body = {"text": "Doctor Mehta", "segments": [{"avg_logprob": -0.5}]}
        return httpx2.Response(200, json=body)

    result = await _client(httpx2.MockTransport(handler)).transcribe(PCM, "Doctor Mehta. " * 90)
    await _client(httpx2.MockTransport(handler)).transcribe(PCM)

    assert result.confidence == -0.5
    assert b'name="prompt"' in seen[0]
    assert seen[0].count(b"Doctor Mehta.") <= 800 // 14
    assert b'name="prompt"' not in seen[1]


async def test_the_local_model_gets_the_same_hint() -> None:
    local = ScriptedSTT(["from local"])

    await FallbackSTT(ScriptedSTT([RuntimeError("down")]), local).transcribe(PCM, "Doctor Mehta")

    assert local.hints == ["Doctor Mehta"]
