import itertools
import uuid
from datetime import UTC, date, datetime, time
from typing import Annotated, Self

from pydantic import AfterValidator, AwareDatetime, Field, model_validator

from receptionist.core.schemas import RequestModel, ResponseModel
from receptionist.modules.customers.schemas import CustomerInput
from receptionist.modules.scheduling.models import (
    Booking,
    BookingSource,
    BookingStatus,
    ChangeRequestKind,
    ChangeRequestStatus,
    SlotHold,
    TimeOff,
)


def _naive_time(value: time) -> time:
    if value.tzinfo is not None:
        raise ValueError("working hours are local to the tenant; omit the UTC offset")
    return value


LocalTime = Annotated[time, AfterValidator(_naive_time)]


class Shift(RequestModel):
    weekday: int = Field(ge=1, le=7, description="ISO 8601: 1 = Monday ... 7 = Sunday")
    start_time: LocalTime
    end_time: LocalTime

    @model_validator(mode="after")
    def _ends_after_start(self) -> Self:
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be after start_time")
        return self


class WeeklyHoursUpdate(RequestModel):
    """The staff member's complete week; it replaces whatever was there."""

    shifts: list[Shift]

    @model_validator(mode="after")
    def _no_overlapping_shifts(self) -> Self:
        ordered = sorted(self.shifts, key=lambda s: (s.weekday, s.start_time))
        for earlier, later in itertools.pairwise(ordered):
            if earlier.weekday == later.weekday and later.start_time < earlier.end_time:
                raise ValueError(f"shifts overlap on weekday {earlier.weekday}")
        return self


class ShiftRead(ResponseModel):
    weekday: int
    start_time: time
    end_time: time


class WeeklyHoursRead(ResponseModel):
    staff_id: uuid.UUID
    shifts: list[ShiftRead]


class TimeOffCreate(RequestModel):
    start: AwareDatetime
    end: AwareDatetime
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _ends_after_start(self) -> Self:
        if self.end <= self.start:
            raise ValueError("end must be after start")
        return self


class TimeOffRead(ResponseModel):
    id: uuid.UUID
    staff_id: uuid.UUID
    start: datetime
    end: datetime
    reason: str | None

    @classmethod
    def from_model(cls, row: TimeOff) -> Self:
        assert row.during.lower is not None  # noqa: S101  # guaranteed by a CHECK constraint
        assert row.during.upper is not None  # noqa: S101
        return cls(
            id=row.id,
            staff_id=row.staff_id,
            start=row.during.lower.astimezone(UTC),
            end=row.during.upper.astimezone(UTC),
            reason=row.reason,
        )


class Slot(ResponseModel):
    staff_id: uuid.UUID
    start: datetime
    end: datetime


class AvailabilityRead(ResponseModel):
    timezone: str
    first_day: date
    days: int
    duration_minutes: int
    slots: list[Slot]


class BookingCreate(RequestModel):
    staff_id: uuid.UUID
    service_id: uuid.UUID
    start: AwareDatetime
    customer: CustomerInput
    notes: str | None = Field(default=None, max_length=2000)


class BookingReschedule(RequestModel):
    start: AwareDatetime
    staff_id: uuid.UUID | None = Field(
        default=None, description="Move to another staff member; omit to keep the current one."
    )


class BookingRead(ResponseModel):
    id: uuid.UUID
    staff_id: uuid.UUID
    service_id: uuid.UUID
    customer_id: uuid.UUID
    call_id: uuid.UUID | None
    start: datetime
    end: datetime
    status: BookingStatus
    source: BookingSource
    notes: str | None
    cancelled_at: datetime | None
    created_at: datetime
    updated_at: datetime
    # The default is for results saved by an earlier version, replayed for a repeated request.
    customer_name: str | None = Field(
        default=None, description="Who this booking is for, if a name was given."
    )

    @classmethod
    def from_model(cls, row: Booking) -> Self:
        assert row.during.lower is not None  # noqa: S101  # guaranteed by a CHECK constraint
        assert row.during.upper is not None  # noqa: S101
        return cls(
            id=row.id,
            staff_id=row.staff_id,
            service_id=row.service_id,
            customer_id=row.customer_id,
            call_id=row.call_id,
            start=row.during.lower.astimezone(UTC),
            end=row.during.upper.astimezone(UTC),
            status=row.status,
            source=row.source,
            notes=row.notes,
            cancelled_at=row.cancelled_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
            customer_name=row.customer_name,
        )


class BookingListItem(BookingRead):
    """A booking as the dashboard lists it: with who it's for, not just an id."""

    customer_phone: str
    previous_visits: int = Field(
        description="The customer's confirmed appointments that had already happened before this "
        "one. 0 means a new patient; customers are told apart by phone number."
    )


class ChangeRequestCreate(RequestModel):
    kind: ChangeRequestKind
    start: AwareDatetime | None = Field(default=None, description="Required to reschedule.")
    reason: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _start_matches_kind(self) -> Self:
        if (self.kind is ChangeRequestKind.RESCHEDULE) != (self.start is not None):
            raise ValueError("start is required to reschedule, and not allowed to cancel")
        return self


class ChangeRequestDecision(RequestModel):
    note: str | None = Field(default=None, max_length=1000)


class ChangeRequestRead(ResponseModel):
    id: uuid.UUID
    booking_id: uuid.UUID
    kind: ChangeRequestKind
    status: ChangeRequestStatus
    new_start: datetime | None
    reason: str | None
    requested_by: uuid.UUID
    decided_by: uuid.UUID | None
    decided_at: datetime | None
    decision_note: str | None
    created_at: datetime


class ChangeRequestListItem(ChangeRequestRead):
    """A request with the booking it is about, so it can be decided without looking it up."""

    booking: BookingListItem


class SlotHoldRead(ResponseModel):
    id: uuid.UUID
    staff_id: uuid.UUID
    service_id: uuid.UUID
    call_id: uuid.UUID
    customer_id: uuid.UUID | None
    start: datetime
    end: datetime
    expires_at: datetime

    @classmethod
    def from_model(cls, row: SlotHold) -> Self:
        assert row.during.lower is not None  # noqa: S101  # guaranteed by a CHECK constraint
        assert row.during.upper is not None  # noqa: S101
        return cls(
            id=row.id,
            staff_id=row.staff_id,
            service_id=row.service_id,
            call_id=row.call_id,
            customer_id=row.customer_id,
            start=row.during.lower.astimezone(UTC),
            end=row.during.upper.astimezone(UTC),
            expires_at=row.expires_at,
        )
