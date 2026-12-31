"""Text messages sent from an Android phone running SMS Gateway for Android.

The free, open-source app (github.com/capcom6/android-sms-gateway) turns the phone into an SMS
API. Messages go out from the phone's own SIM, so they cost what the phone's plan charges for
texts, which is often nothing. The app either listens on the phone's Wi-Fi address (local
server: nothing leaves your network but the text itself) or relays through its cloud server.

Each message is sent with our own id, so if a send is repeated after a crash, the app answers
409 instead of texting the patient twice.
"""

from typing import Any

import httpx2

from receptionist.integrations.messaging.base import (
    DeliveryState,
    Handover,
    SenderStatus,
    SmsRejectedError,
    SmsRetryableError,
)

# How long the phone may keep trying before it gives up on a message, in seconds. A reminder
# that arrives a day late is worse than none.
MESSAGE_TTL_SECONDS = 12 * 60 * 60

_STATES = {
    "Pending": DeliveryState.PENDING,
    "Processed": DeliveryState.PENDING,
    "Sent": DeliveryState.SENT,
    "Delivered": DeliveryState.DELIVERED,
    "Failed": DeliveryState.FAILED,
    "Cancelling": DeliveryState.FAILED,
    "Cancelled": DeliveryState.FAILED,
}

_UNREACHABLE = (
    "Couldn't reach the phone. Check that it is on the same Wi-Fi as this computer and that the "
    "SMS Gateway app's server is started."
)
_WRONG_LOGIN = (
    "The phone refused the username or password. Copy them again from the SMS Gateway app into "
    "ANDROID_SMS_USERNAME and ANDROID_SMS_PASSWORD."
)


def _handover(data: Any, fallback_id: str) -> Handover:
    if not isinstance(data, dict):
        return Handover(provider_id=fallback_id, state=DeliveryState.PENDING)
    state = _STATES.get(str(data.get("state")), DeliveryState.PENDING)
    error = None
    recipients = data.get("recipients")
    if isinstance(recipients, list):
        for recipient in recipients:
            if isinstance(recipient, dict) and recipient.get("error"):
                error = str(recipient["error"])[:300]
    if state is DeliveryState.FAILED and error is None:
        error = "The phone couldn't send it." if data.get("state") == "Failed" else "Cancelled."
    return Handover(provider_id=str(data.get("id") or fallback_id), state=state, error=error)


def _reason(response: httpx2.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text[:200] or f"HTTP {response.status_code}"
    if isinstance(data, dict):
        for field in ("message", "error", "detail"):
            if data.get(field):
                return str(data[field])[:200]
    return f"HTTP {response.status_code}"


class AndroidSmsGateway:
    provider = "android"
    sends = True

    def __init__(
        self,
        *,
        base_url: str,
        username: str,
        password: str,
        timeout_seconds: float,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx2.AsyncClient(
            base_url=base_url.rstrip("/"),
            auth=(username, password),
            timeout=timeout_seconds,
            transport=transport,
        )
        # The app's current address for messages. Older versions only know the singular one.
        self._path = "/messages"

    async def _post_message(self, body: dict[str, Any]) -> httpx2.Response:
        response = await self._client.post(self._path, json=body)
        if response.status_code in (404, 405) and self._path == "/messages":
            self._path = "/message"
            response = await self._client.post(self._path, json=body)
        return response

    async def send(self, message_id: str, to: str, text: str) -> Handover:
        body = {
            "id": message_id,
            "textMessage": {"text": text},
            "phoneNumbers": [to],
            "withDeliveryReport": True,
            "ttl": MESSAGE_TTL_SECONDS,
        }
        try:
            response = await self._post_message(body)
        except httpx2.TimeoutException as error:
            raise SmsRetryableError("The phone didn't answer in time.") from error
        except httpx2.TransportError as error:
            raise SmsRetryableError(_UNREACHABLE) from error

        if response.status_code == 409:
            # Already handed over by an earlier attempt that didn't get to record it.
            return Handover(provider_id=message_id, state=DeliveryState.PENDING)
        if response.status_code in (401, 403):
            raise SmsRejectedError(_WRONG_LOGIN)
        if response.status_code in (404, 405):
            raise SmsRejectedError(
                "The SMS Gateway app didn't recognise the request. Check ANDROID_SMS_URL."
            )
        if response.status_code == 400:
            raise SmsRejectedError(f"The phone rejected the message: {_reason(response)}")
        if not response.is_success:
            raise SmsRetryableError(
                f"The phone couldn't take the message right now ({_reason(response)})."
            )
        try:
            data = response.json()
        except ValueError:
            data = None
        return _handover(data, message_id)

    async def delivery(self, provider_id: str) -> Handover | None:
        try:
            response = await self._client.get(f"{self._path}/{provider_id}")
        except httpx2.HTTPError:
            return None
        if not response.is_success:
            return None
        try:
            return _handover(response.json(), provider_id)
        except ValueError:
            return None

    async def status(self) -> SenderStatus:
        try:
            response = await self._client.get("/health")
        except httpx2.HTTPError:
            return SenderStatus(self.provider, True, False, _UNREACHABLE)
        if response.status_code in (401, 403):
            return SenderStatus(self.provider, True, False, _WRONG_LOGIN)
        if response.status_code == 404:
            # The cloud server doesn't report the phone's health here.
            return SenderStatus(
                self.provider,
                True,
                None,
                "Connected through the SMS Gateway cloud server. Send a test message to check "
                "the phone.",
            )
        try:
            data = response.json()
        except ValueError:
            data = {}
        checks = data.get("checks") if isinstance(data, dict) else None
        battery = None
        if isinstance(checks, dict):
            level = checks.get("battery:level")
            if isinstance(level, dict) and isinstance(level.get("observedValue"), int | float):
                battery = int(level["observedValue"])
        health = data.get("status") if isinstance(data, dict) else None
        if not response.is_success or health == "fail":
            return SenderStatus(
                self.provider,
                True,
                False,
                "The phone answered but reports a problem. Open the SMS Gateway app to check it.",
                battery,
            )
        detail = "The phone is connected and ready to send."
        if health == "warn":
            detail = "The phone is connected, but the app reports a warning: check the app."
        return SenderStatus(self.provider, True, True, detail, battery)

    async def aclose(self) -> None:
        await self._client.aclose()
