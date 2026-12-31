"""How text messages leave the system. Everything else only knows this interface."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class DeliveryState(StrEnum):
    PENDING = "pending"  # the sender has it and hasn't reported sending it yet
    SENT = "sent"
    DELIVERED = "delivered"  # the network confirmed it reached the phone
    FAILED = "failed"


@dataclass(frozen=True)
class Handover:
    """The sender accepted a message. `provider_id` finds it again to ask how it went."""

    provider_id: str
    state: DeliveryState
    error: str | None = None


@dataclass(frozen=True)
class SenderStatus:
    """What the dashboard shows about the sender. `reachable` is None when it can't tell."""

    provider: str
    sends: bool
    reachable: bool | None
    detail: str
    battery_percent: int | None = None


class SmsError(Exception):
    """A message couldn't be handed over. `detail` is shown to the clinic."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class SmsRetryableError(SmsError):
    """Probably passes: the phone was off, asleep or away from the Wi-Fi. Try again later."""


class SmsRejectedError(SmsError):
    """Trying again won't help until someone changes something: a wrong number or password."""


class SmsSender(Protocol):
    @property
    def provider(self) -> str: ...

    @property
    def sends(self) -> bool:
        """False for the outbox, which keeps messages without sending them."""
        ...

    async def send(self, message_id: str, to: str, text: str) -> Handover:
        """Hand one message over. Sending the same `message_id` twice sends it once.

        Raises SmsRetryableError or SmsRejectedError.
        """
        ...

    async def delivery(self, provider_id: str) -> Handover | None:
        """How a message handed over earlier is doing. None if that can't be told right now."""
        ...

    async def status(self) -> SenderStatus: ...

    async def aclose(self) -> None: ...


class OutboxOnly:
    """Keeps every message in the dashboard and sends none: the default, until a phone is set up."""

    provider = "outbox"
    sends = False

    async def send(self, message_id: str, to: str, text: str) -> Handover:  # noqa: ARG002
        raise SmsRejectedError("No phone is connected, so messages are kept in the outbox only.")

    async def delivery(self, provider_id: str) -> Handover | None:  # noqa: ARG002
        return None

    async def status(self) -> SenderStatus:
        return SenderStatus(
            provider=self.provider,
            sends=False,
            reachable=None,
            detail="Messages are saved here but not sent. Connect an Android phone to send them.",
        )

    async def aclose(self) -> None:
        return None
