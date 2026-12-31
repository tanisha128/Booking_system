"""Texts to patients: queued with the booking change they are about, sent by the worker.

The booking rules call `booking_changed` inside their own transaction (a transactional
outbox): if the booking is saved, so is its message, and if it rolls back, no message exists.
The worker sends queued messages a few seconds later, so a slow or switched-off phone never
holds up a caller.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from receptionist.core.errors import InvalidRequestError, NotFoundError
from receptionist.integrations.messaging.base import (
    DeliveryState,
    SmsError,
    SmsRetryableError,
    SmsSender,
)
from receptionist.modules.catalog.service import CatalogService
from receptionist.modules.customers.service import CustomerService
from receptionist.modules.messaging.models import Message, MessageKind, MessageStatus
from receptionist.modules.messaging.repository import DueReminder, MessagingRepository
from receptionist.modules.messaging.schemas import MessageRead
from receptionist.modules.messaging.texts import BookingFacts, booking_text, check_text, clean_name
from receptionist.modules.scheduling.schemas import BookingRead
from receptionist.modules.tenancy.service import TenancyService

logger = logging.getLogger(__name__)

# Waits before trying an unreachable phone again. After the last one the message fails.
RETRY_DELAYS = (
    timedelta(minutes=1),
    timedelta(minutes=2),
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(minutes=30),
)
SEND_BATCH = 10
# How long to keep asking the phone whether a message went out.
DELIVERY_WATCH = timedelta(days=1)
REMINDER_BATCH = 100

_NOT_SENT_BY_OUTBOX = "No phone is connected, so this message was kept in the outbox only."
_TOO_LATE = "Not sent: the appointment had already started."
_NOT_SENT_FOR_SAMPLE = "Not sent: this is a sample clinic, and its texts never leave the outbox."


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class BookingDetails:
    """What a text needs to know about a booking."""

    id: uuid.UUID
    start: datetime
    customer_id: uuid.UUID
    service_id: uuid.UUID
    staff_id: uuid.UUID
    customer_name: str | None

    @classmethod
    def of(cls, booking: BookingRead | DueReminder) -> "BookingDetails":
        return cls(
            id=booking.id,
            start=booking.start,
            customer_id=booking.customer_id,
            service_id=booking.service_id,
            staff_id=booking.staff_id,
            customer_name=booking.customer_name,
        )


_DELIVERY_STATUS = {
    DeliveryState.PENDING: MessageStatus.SENDING,
    DeliveryState.SENT: MessageStatus.SENT,
    DeliveryState.DELIVERED: MessageStatus.DELIVERED,
    DeliveryState.FAILED: MessageStatus.FAILED,
}


class MessagingService:
    def __init__(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._tenant_id = tenant_id
        self._now = now
        self._repository = MessagingRepository(session, tenant_id)
        self._catalog = CatalogService(session, tenant_id)
        self._customers = CustomerService(session, tenant_id)
        self._tenancy = TenancyService(session, tenant_id)

    # --- Queueing ---------------------------------------------------------------

    async def booking_changed(self, booking: BookingRead, kind: MessageKind) -> None:
        """Queue the patient's text about a booking just made, moved or cancelled.

        Nothing is queued about an appointment that has already started.
        """
        if booking.start <= self._now():
            return
        await self._queue_about(BookingDetails.of(booking), kind)

    async def _queue_about(self, booking: BookingDetails, kind: MessageKind) -> Message:
        tenant = await self._tenancy.get_tenant()
        timezone = await self._tenancy.timezone()
        customer = await self._customers.get(booking.customer_id)
        service, staff = await self._catalog.names(booking.service_id, booking.staff_id)
        facts = BookingFacts(
            clinic=tenant.name,
            service=service,
            staff=staff,
            start=booking.start,
            timezone=timezone,
            customer_name=customer.name,
            booked_for=booking.customer_name,
        )
        message = Message(
            tenant_id=self._tenant_id,
            booking_id=booking.id,
            kind=kind,
            to_phone=customer.phone_e164,
            recipient_name=clean_name(booking.customer_name or customer.name, tenant.name),
            body=booking_text(kind, facts, self._now()),
            appointment_at=booking.start,
            status=MessageStatus.QUEUED,
        )
        await self._repository.add(message)
        return message

    async def queue_check(self, phone: str) -> MessageRead:
        """A test text from the dashboard, to see that the phone sends."""
        tenant = await self._tenancy.get_tenant()
        message = Message(
            tenant_id=self._tenant_id,
            kind=MessageKind.TEST,
            to_phone=phone,
            body=check_text(tenant.name),
            status=MessageStatus.QUEUED,
        )
        await self._repository.add(message)
        return MessageRead.model_validate(message)

    async def queue_reminders(self) -> int:
        """A reminder a day before each appointment that was booked further ahead than that.

        Safe to run often and side by side: each appointment time gets one reminder at most,
        which a unique index makes sure of.
        """
        queued = 0
        for due in await self._repository.due_reminders(self._now(), REMINDER_BATCH):
            await self._queue_about(BookingDetails.of(due), MessageKind.REMINDER)
            queued += 1
        return queued

    # --- The dashboard ------------------------------------------------------------

    async def list_messages(
        self, status: MessageStatus | None = None, limit: int = 200
    ) -> list[MessageRead]:
        rows = await self._repository.list_messages(status, limit)
        return [MessageRead.model_validate(row) for row in rows]

    async def retry(self, message_id: uuid.UUID) -> MessageRead:
        """Send a failed or outbox-only message again, now."""
        message = await self._repository.lock(message_id)
        if message is None:
            raise NotFoundError("Message not found.")
        if message.status not in (MessageStatus.FAILED, MessageStatus.NOT_SENT):
            raise InvalidRequestError("Only a failed or unsent message can be sent again.")
        message.status = MessageStatus.QUEUED
        message.attempts = 0
        message.error = None
        message.send_after = self._now()
        await self._repository.save(message)
        return MessageRead.model_validate(message)

    # --- The worker ---------------------------------------------------------------

    async def send_due(self, sender: SmsSender) -> int:
        """Hand queued messages to the sender. Returns how many it accepted."""
        handed = 0
        now = self._now()
        # A sample clinic's patients are made up, and its numbers may well be someone's real one.
        sample = await self._tenancy.is_guest()
        for message in await self._repository.due_for_sending(now, SEND_BATCH):
            if sample:
                message.status = MessageStatus.NOT_SENT
                message.error = _NOT_SENT_FOR_SAMPLE
            elif not sender.sends:
                message.status = MessageStatus.NOT_SENT
                message.provider = sender.provider
                message.error = _NOT_SENT_BY_OUTBOX
            elif message.appointment_at is not None and message.appointment_at <= now:
                message.status = MessageStatus.FAILED
                message.error = _TOO_LATE
            else:
                handed += await self._send(message, sender, now)
            await self._repository.save(message)
        return handed

    async def _send(self, message: Message, sender: SmsSender, now: datetime) -> int:
        message.attempts += 1
        message.provider = sender.provider
        try:
            handover = await sender.send(str(message.id), message.to_phone, message.body)
        except SmsError as error:
            retry = isinstance(error, SmsRetryableError) and message.attempts <= len(RETRY_DELAYS)
            message.error = error.detail
            if retry:
                message.send_after = now + RETRY_DELAYS[message.attempts - 1]
            else:
                message.status = MessageStatus.FAILED
            logger.info(
                "text message not handed over",
                extra={"message_id": str(message.id), "retry": retry, "reason": error.detail},
            )
            return 0
        message.provider_message_id = handover.provider_id
        message.error = handover.error
        self._apply(message, handover.state, now)
        return 1

    def _apply(self, message: Message, state: DeliveryState, now: datetime) -> None:
        message.status = _DELIVERY_STATUS[state]
        if state in (DeliveryState.SENT, DeliveryState.DELIVERED) and message.sent_at is None:
            message.sent_at = now

    async def refresh_deliveries(self, sender: SmsSender) -> int:
        """Ask the sender how handed-over messages are doing. Returns how many changed."""
        if not sender.sends:
            return 0
        now = self._now()
        changed = 0
        for message in await self._repository.awaiting_delivery(now - DELIVERY_WATCH, SEND_BATCH):
            assert message.provider_message_id is not None  # noqa: S101  # selected for it
            handover = await sender.delivery(message.provider_message_id)
            if handover is None or handover.state is DeliveryState.PENDING:
                continue
            self._apply(message, handover.state, now)
            message.error = handover.error
            await self._repository.save(message)
            changed += 1
        return changed
