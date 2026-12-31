"""A sender for tests: remembers what it was given and fails on request."""

from dataclasses import dataclass, field

from receptionist.integrations.messaging.base import (
    DeliveryState,
    Handover,
    SenderStatus,
    SmsError,
)


@dataclass
class FakeSmsSender:
    provider: str = "fake"
    sends: bool = True
    sent: list[tuple[str, str, str]] = field(default_factory=list)
    # Raised by the next sends, one each, before they start succeeding.
    failures: list[SmsError] = field(default_factory=list)
    # What delivery() reports for every message.
    reported: DeliveryState = DeliveryState.DELIVERED

    async def send(self, message_id: str, to: str, text: str) -> Handover:
        if self.failures:
            raise self.failures.pop(0)
        self.sent.append((message_id, to, text))
        return Handover(provider_id=f"fake-{message_id}", state=DeliveryState.PENDING)

    async def delivery(self, provider_id: str) -> Handover | None:
        error = "Number not in service" if self.reported is DeliveryState.FAILED else None
        return Handover(provider_id=provider_id, state=self.reported, error=error)

    async def status(self) -> SenderStatus:
        return SenderStatus(self.provider, self.sends, True, "Fake sender.")

    async def aclose(self) -> None:
        return None
