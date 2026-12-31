import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from receptionist.core.db import (
    E164_PATTERN,
    Base,
    IdMixin,
    TenantMixin,
    TimestampsMixin,
    text_enum,
)


class MessageKind(StrEnum):
    BOOKING_CONFIRMED = "booking_confirmed"
    BOOKING_MOVED = "booking_moved"
    BOOKING_CANCELLED = "booking_cancelled"
    REMINDER = "reminder"
    TEST = "test"  # sent from the dashboard to check the phone works


class MessageStatus(StrEnum):
    QUEUED = "queued"  # waiting for the worker to send it
    SENDING = "sending"  # handed to the phone, which hasn't said it went out yet
    SENT = "sent"
    DELIVERED = "delivered"  # the network confirmed it reached the patient's phone
    FAILED = "failed"
    NOT_SENT = "not_sent"  # no phone is connected: kept in the outbox only


class Message(IdMixin, TenantMixin, TimestampsMixin, Base):
    """A text to a patient. The outbox: written in the same transaction as the booking change
    it is about, so a message is queued exactly when that change is saved, never otherwise.
    """

    __tablename__ = "messages"

    booking_id: Mapped[uuid.UUID | None]
    kind: Mapped[MessageKind] = mapped_column(text_enum(MessageKind, "message_kind"))
    to_phone: Mapped[str]
    recipient_name: Mapped[str | None]
    body: Mapped[str]
    # The appointment time the message is about, so a booking moved to a new day gets a new
    # reminder, and the same time never gets two.
    appointment_at: Mapped[datetime | None]
    status: Mapped[MessageStatus] = mapped_column(
        text_enum(MessageStatus, "message_status"), default=MessageStatus.QUEUED
    )
    provider: Mapped[str | None]
    provider_message_id: Mapped[str | None]
    error: Mapped[str | None]
    attempts: Mapped[int] = mapped_column(SmallInteger, default=0, server_default=text("0"))
    send_after: Mapped[datetime] = mapped_column(server_default=func.now())
    sent_at: Mapped[datetime | None]

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "booking_id"], ["bookings.tenant_id", "bookings.id"]),
        CheckConstraint(f"to_phone ~ '{E164_PATTERN}'", name="to_phone_e164_format"),
        CheckConstraint("char_length(body) BETWEEN 1 AND 1000", name="body_length"),
        CheckConstraint("(kind = 'test') = (booking_id IS NULL)", name="booking_matches_kind"),
        CheckConstraint("attempts >= 0", name="attempts_not_negative"),
        Index(
            "uq_messages_one_reminder",
            "tenant_id",
            "booking_id",
            "appointment_at",
            unique=True,
            postgresql_where=text("kind = 'reminder'"),
        ),
        Index(None, "tenant_id", "created_at"),
        Index(None, "tenant_id", "booking_id"),
        # The worker's question across all clinics: what is due to go out?
        Index("ix_messages_due", "send_after", postgresql_where=text("status = 'queued'")),
    )
