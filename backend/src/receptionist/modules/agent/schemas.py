"""What the model may send to each tool, and the API for trying the agent as text.

Tool arguments reject unknown fields, so the model can never name a tenant, a call or
a customer: those are supplied by the server (see tools.CallContext).
"""

import uuid
from typing import Annotated, Any

from pydantic import BeforeValidator, Field

from receptionist.core.schemas import RequestModel, ResponseModel
from receptionist.modules.calls.models import HandoffReason


def _blank_to_none(value: Any) -> Any:
    """Small models often send "" or "null" for an optional field they mean to leave out."""
    if isinstance(value, str) and value.strip().casefold() in {"", "none", "null", "any"}:
        return None
    return value


Optional = Annotated[str | None, BeforeValidator(_blank_to_none)]


class CheckAvailabilityArgs(RequestModel):
    service: str = Field(min_length=1)
    date: str = Field(min_length=1, description="YYYY-MM-DD")
    staff: Optional = None
    time: Optional = Field(default=None, description="HH:MM, if the caller named a time")


class HoldSlotArgs(RequestModel):
    service: str = Field(min_length=1)
    start: str = Field(min_length=1, description="YYYY-MM-DDTHH:MM, clinic local time")
    staff: Optional = None


class ConfirmBookingArgs(RequestModel):
    name: Optional = None


class RescheduleArgs(RequestModel):
    start: str = Field(min_length=1, description="YYYY-MM-DDTHH:MM, clinic local time")
    booking: Optional = None


class CancelBookingArgs(RequestModel):
    booking: Optional = None


class HandoffArgs(RequestModel):
    reason: HandoffReason = HandoffReason.CALLER_REQUEST
    note: Optional = None


class StartCallRequest(RequestModel):
    caller_phone: str | None = Field(default=None, max_length=32)


class CallerMessage(RequestModel):
    text: str = Field(min_length=1, max_length=2000)


class AgentReply(ResponseModel):
    text: str
    handed_off: bool = False


class StartedCall(ResponseModel):
    call_id: uuid.UUID
