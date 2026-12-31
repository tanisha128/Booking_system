import uuid
from datetime import datetime

from pydantic import Field

from receptionist.core.db import E164_PATTERN
from receptionist.core.schemas import RequestModel, ResponseModel
from receptionist.modules.messaging.models import MessageKind, MessageStatus


class MessageRead(ResponseModel):
    id: uuid.UUID
    booking_id: uuid.UUID | None
    kind: MessageKind
    to_phone: str
    recipient_name: str | None
    body: str
    appointment_at: datetime | None
    status: MessageStatus
    error: str | None = Field(description="Why it failed, or why it is waiting to try again.")
    attempts: int
    created_at: datetime
    updated_at: datetime
    sent_at: datetime | None


class SenderRead(ResponseModel):
    """How texts leave the clinic, and whether that works right now."""

    provider: str = Field(description="outbox, or android for a connected phone.")
    sends: bool = Field(description="False when messages are only kept in the outbox.")
    reachable: bool | None = Field(description="None when the sender can't tell.")
    detail: str
    battery_percent: int | None


class CheckMessageCreate(RequestModel):
    """A test text, to check the phone sends."""

    phone: str = Field(
        pattern=E164_PATTERN,
        description="With the country code, for example +919876543210.",
    )
