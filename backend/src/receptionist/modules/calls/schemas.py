import uuid
from datetime import date, datetime
from typing import Any

from pydantic import Field

from receptionist.core.schemas import RequestModel, ResponseModel
from receptionist.modules.calls.models import (
    CallChannel,
    CallEventType,
    CallStatus,
    HandoffReason,
    HandoffStatus,
)


class CallRead(ResponseModel):
    id: uuid.UUID
    phone_number_id: uuid.UUID | None
    customer_id: uuid.UUID | None
    caller_phone: str | None
    channel: CallChannel
    status: CallStatus
    provider_call_id: str | None
    started_at: datetime
    ended_at: datetime | None
    summary: str | None


class CallListItem(CallRead):
    """A call as the calls list shows it: who rang, and what came of it."""

    caller_name: str | None
    booked: int
    moved: int
    cancelled: int
    handed_off: bool


class CallEventRead(ResponseModel):
    seq: int
    type: CallEventType
    occurred_at: datetime
    latency_ms: int | None
    payload: dict[str, Any]


class ActivityDay(ResponseModel):
    day: date
    calls: int
    handed_off: int
    booked: int


class CallActivity(ResponseModel):
    """What happened on the calls started in a window, from the replayable log."""

    calls: int
    completed_calls: int
    average_call_seconds: float | None
    handed_off_calls: int
    handoffs_by_reason: dict[str, int]
    booked: int
    moved: int
    cancelled: int
    interruptions: int
    voice_turns: int
    voice_median_ms: int | None
    voice_p95_ms: int | None
    speech_to_text_median_ms: int | None
    agent_median_ms: int | None
    first_audio_median_ms: int | None
    tool_calls: int
    tool_median_ms: int | None
    tool_p95_ms: int | None
    by_day: list[ActivityDay]


class HandoffRead(ResponseModel):
    id: uuid.UUID
    call_id: uuid.UUID
    reason: HandoffReason
    status: HandoffStatus
    assigned_user_id: uuid.UUID | None
    notes: str | None
    resolved_at: datetime | None
    created_at: datetime
    updated_at: datetime


class HandoffResolve(RequestModel):
    notes: str | None = Field(default=None, max_length=2000)
