"""The Android phone sender against a stand-in phone: no network and no real phone."""

import json
from collections.abc import Callable

import httpx2
import pytest

from receptionist.integrations.messaging.android import MESSAGE_TTL_SECONDS, AndroidSmsGateway
from receptionist.integrations.messaging.base import (
    DeliveryState,
    SmsRejectedError,
    SmsRetryableError,
)

BASE = "http://192.168.1.20:8080"
Handler = Callable[[httpx2.Request], httpx2.Response]


def _gateway(handler: Handler) -> AndroidSmsGateway:
    return AndroidSmsGateway(
        base_url=BASE + "/",
        username="sms",
        password="phone-password",
        timeout_seconds=5,
        transport=httpx2.MockTransport(handler),
    )


async def test_sends_with_our_id_and_reads_the_phones_answer() -> None:
    seen: list[httpx2.Request] = []

    def phone(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            202,
            json={
                "id": "msg-1",
                "state": "Pending",
                "recipients": [{"phoneNumber": "+919876543210", "state": "Pending"}],
            },
        )

    handover = await _gateway(phone).send("msg-1", "+919876543210", "Hello")

    assert handover.provider_id == "msg-1"
    assert handover.state is DeliveryState.PENDING
    request = seen[0]
    assert str(request.url) == BASE + "/messages"
    assert request.headers["authorization"].startswith("Basic ")
    assert json.loads(request.content) == {
        "id": "msg-1",
        "textMessage": {"text": "Hello"},
        "phoneNumbers": ["+919876543210"],
        "withDeliveryReport": True,
        "ttl": MESSAGE_TTL_SECONDS,
    }


async def test_a_repeated_send_is_not_texted_twice() -> None:
    def phone(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(409, json={"message": "Message with the same ID already exists"})

    handover = await _gateway(phone).send("msg-1", "+919876543210", "Hello")

    assert (handover.provider_id, handover.state) == ("msg-1", DeliveryState.PENDING)


async def test_falls_back_to_the_older_address_for_messages() -> None:
    paths: list[str] = []

    def phone(request: httpx2.Request) -> httpx2.Response:
        paths.append(request.url.path)
        if request.url.path == "/messages":
            return httpx2.Response(404)
        return httpx2.Response(202, json={"id": "msg-1", "state": "Sent"})

    gateway = _gateway(phone)
    first = await gateway.send("msg-1", "+919876543210", "Hello")
    await gateway.send("msg-2", "+919876543210", "Again")

    assert first.state is DeliveryState.SENT
    assert paths == ["/messages", "/message", "/message"]


@pytest.mark.parametrize(
    ("answer", "error", "says"),
    [
        (httpx2.Response(401), SmsRejectedError, "username or password"),
        (httpx2.Response(400, json={"message": "invalid phone"}), SmsRejectedError, "invalid"),
        (httpx2.Response(503, json={"message": "queue full"}), SmsRetryableError, "queue full"),
    ],
)
async def test_tells_failures_that_pass_from_ones_that_need_a_fix(
    answer: httpx2.Response, error: type[Exception], says: str
) -> None:
    with pytest.raises(error, match=says):
        await _gateway(lambda _: answer).send("msg-1", "+919876543210", "Hello")


async def test_a_phone_that_is_off_is_worth_trying_again() -> None:
    def phone(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route to host", request=request)

    with pytest.raises(SmsRetryableError, match="same Wi-Fi"):
        await _gateway(phone).send("msg-1", "+919876543210", "Hello")


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("Processed", DeliveryState.PENDING),
        ("Sent", DeliveryState.SENT),
        ("Delivered", DeliveryState.DELIVERED),
        ("Failed", DeliveryState.FAILED),
    ],
)
async def test_reads_how_a_message_is_doing(state: str, expected: DeliveryState) -> None:
    def phone(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/messages/msg-1"
        recipient = {"phoneNumber": "+919876543210", "state": state}
        if state == "Failed":
            recipient["error"] = "RESULT_ERROR_GENERIC_FAILURE"
        return httpx2.Response(200, json={"id": "msg-1", "state": state, "recipients": [recipient]})

    handover = await _gateway(phone).delivery("msg-1")

    assert handover is not None
    assert handover.state is expected
    if expected is DeliveryState.FAILED:
        assert handover.error == "RESULT_ERROR_GENERIC_FAILURE"


async def test_delivery_is_unknown_while_the_phone_is_away() -> None:
    def phone(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route to host", request=request)

    assert await _gateway(phone).delivery("msg-1") is None


async def test_reports_the_phones_health_and_battery() -> None:
    def phone(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/health"
        return httpx2.Response(
            200,
            json={
                "status": "pass",
                "checks": {"battery:level": {"observedValue": 82, "status": "pass"}},
            },
        )

    status = await _gateway(phone).status()

    assert (status.reachable, status.battery_percent) == (True, 82)


async def test_says_when_the_phone_cant_be_reached() -> None:
    def phone(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route to host", request=request)

    status = await _gateway(phone).status()

    assert status.reachable is False
    assert "same Wi-Fi" in status.detail
