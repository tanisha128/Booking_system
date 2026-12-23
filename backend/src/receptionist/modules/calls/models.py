import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Identity,
    Index,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from receptionist.core.db import (
    Base,
    IdMixin,
    TenantMixin,
    TimestampsMixin,
    text_enum,
)


class CallChannel(StrEnum):
    WEBRTC = "webrtc"
    PSTN = "pstn"


class CallStatus(StrEnum):
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"


class CallEventType(StrEnum):
    CALL_STARTED = "call_started"
    CALLER_TURN = "caller_turn"
    AGENT_TURN = "agent_turn"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    HANDOFF = "handoff"
    CALL_ENDED = "call_ended"
    ERROR = "error"
    VOICE_TURN = "voice_turn"  # how long one spoken turn took, step by step
    BARGE_IN = "barge_in"  # the caller talked over a reply


class HandoffReason(StrEnum):
    LOW_CONFIDENCE = "low_confidence"
    REPEATED_MISUNDERSTANDING = "repeated_misunderstanding"
    URGENT = "urgent"
    MEDICAL = "medical"
    CALLER_REQUEST = "caller_request"


class HandoffStatus(StrEnum):
    OPEN = "open"
    CLAIMED = "claimed"
    RESOLVED = "resolved"


class Call(IdMixin, TenantMixin, Base):
    __tablename__ = "calls"

    phone_number_id: Mapped[uuid.UUID | None]  # the number dialed
    customer_id: Mapped[uuid.UUID | None]  # set once the caller is identified
    caller_phone: Mapped[str | None]  # raw caller ID as received; may be absent on WebRTC
    channel: Mapped[CallChannel] = mapped_column(text_enum(CallChannel, "call_channel"))
    status: Mapped[CallStatus] = mapped_column(
        text_enum(CallStatus, "call_status"), default=CallStatus.IN_PROGRESS
    )
    provider_call_id: Mapped[str | None]  # e.g. Twilio CallSid; dedupes webhook retries
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    ended_at: Mapped[datetime | None]
    summary: Mapped[str | None]
    # Next CallEvent.seq. A counter so simultaneous writers queue instead of colliding.
    next_event_seq: Mapped[int] = mapped_column(server_default=text("0"))

    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "provider_call_id"),
        ForeignKeyConstraint(
            ["tenant_id", "phone_number_id"], ["phone_numbers.tenant_id", "phone_numbers.id"]
        ),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        CheckConstraint("ended_at IS NULL OR ended_at >= started_at", name="ends_after_start"),
        Index(None, "tenant_id", "started_at"),
    )


class CallEvent(TenantMixin, Base):
    """Append-only log of everything that happened on a call, ordered by `seq`.

    UPDATE, DELETE and TRUNCATE are rejected by a trigger (see migration), so a
    call can always be replayed exactly as it happened.
    """

    __tablename__ = "call_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    call_id: Mapped[uuid.UUID]
    seq: Mapped[int]  # 0-based position within the call
    type: Mapped[CallEventType] = mapped_column(text_enum(CallEventType, "call_event_type"))
    occurred_at: Mapped[datetime] = mapped_column(server_default=func.now())
    latency_ms: Mapped[int | None]
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "call_id"], ["calls.tenant_id", "calls.id"]),
        UniqueConstraint("tenant_id", "call_id", "seq"),
        CheckConstraint("seq >= 0", name="seq_non_negative"),
        CheckConstraint("latency_ms IS NULL OR latency_ms >= 0", name="latency_non_negative"),
    )


class Handoff(IdMixin, TenantMixin, TimestampsMixin, Base):
    """A call the agent escalated to a human; staff work these from a queue."""

    __tablename__ = "handoffs"

    call_id: Mapped[uuid.UUID]
    reason: Mapped[HandoffReason] = mapped_column(text_enum(HandoffReason, "handoff_reason"))
    status: Mapped[HandoffStatus] = mapped_column(
        text_enum(HandoffStatus, "handoff_status"), default=HandoffStatus.OPEN
    )
    assigned_user_id: Mapped[uuid.UUID | None]
    notes: Mapped[str | None]
    resolved_at: Mapped[datetime | None]

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "call_id"], ["calls.tenant_id", "calls.id"]),
        ForeignKeyConstraint(["tenant_id", "assigned_user_id"], ["users.tenant_id", "users.id"]),
        CheckConstraint(
            "(status = 'resolved') = (resolved_at IS NOT NULL)", name="resolved_at_matches"
        ),
        # One open handoff per call: a retried tool call must not open a second.
        Index(
            "uq_handoffs_one_open",
            "tenant_id",
            "call_id",
            unique=True,
            postgresql_where=text("status <> 'resolved'"),
        ),
        Index(
            "ix_handoffs_queue",
            "tenant_id",
            "created_at",
            postgresql_where=text("status <> 'resolved'"),
        ),
    )
