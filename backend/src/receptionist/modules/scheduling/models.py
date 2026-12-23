import uuid
from datetime import datetime, time, timedelta
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    Computed,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import TSTZRANGE, ExcludeConstraint, Range
from sqlalchemy.orm import Mapped, mapped_column

from receptionist.core.db import (
    BOUNDED_RANGE_SQL,
    Base,
    CreatedAtMixin,
    IdMixin,
    TenantMixin,
    TimestampsMixin,
    text_enum,
)

# Longest booking the schema accepts (services are capped at 720 minutes).
# Overlap queries search `starts_at >= window_start - MAX_BOOKING_DURATION`.
MAX_BOOKING_DURATION = timedelta(hours=12)
_MAX_DURATION_SQL = f"interval '{int(MAX_BOOKING_DURATION.total_seconds())} seconds'"


class BookingStatus(StrEnum):
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"


class ChangeRequestKind(StrEnum):
    CANCEL = "cancel"
    RESCHEDULE = "reschedule"


class ChangeRequestStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class BookingSource(StrEnum):
    AGENT = "agent"
    DASHBOARD = "dashboard"


def _staff_fk(ondelete: str | None = None) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["tenant_id", "staff_id"], ["staff.tenant_id", "staff.id"], ondelete=ondelete
    )


def _bounded(column: str) -> CheckConstraint:
    return CheckConstraint(BOUNDED_RANGE_SQL.format(col=column), name=f"{column}_bounded")


class WorkingHours(IdMixin, TenantMixin, Base):
    """A weekly recurring shift, in the tenant's local time. Split shifts = several rows."""

    __tablename__ = "working_hours"

    staff_id: Mapped[uuid.UUID]
    weekday: Mapped[int] = mapped_column(SmallInteger)  # ISO 8601: 1 = Monday ... 7 = Sunday
    start_time: Mapped[time]
    end_time: Mapped[time]

    __table_args__ = (
        _staff_fk(ondelete="CASCADE"),
        UniqueConstraint("tenant_id", "staff_id", "weekday", "start_time"),
        CheckConstraint("weekday BETWEEN 1 AND 7", name="weekday_iso"),
        CheckConstraint("end_time > start_time", name="ends_after_start"),
    )


class TimeOff(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "time_off"

    staff_id: Mapped[uuid.UUID]
    during: Mapped[Range[datetime]] = mapped_column(TSTZRANGE)
    reason: Mapped[str | None]

    __table_args__ = (
        _staff_fk(ondelete="CASCADE"),
        _bounded("during"),
        Index(None, "staff_id", "during", postgresql_using="gist"),
    )


class Booking(IdMixin, TenantMixin, TimestampsMixin, Base):
    __tablename__ = "bookings"

    staff_id: Mapped[uuid.UUID]
    service_id: Mapped[uuid.UUID]
    customer_id: Mapped[uuid.UUID]
    call_id: Mapped[uuid.UUID | None]  # the call that created it, for audit/replay
    during: Mapped[Range[datetime]] = mapped_column(TSTZRANGE)
    # Why a copy of lower(during): under RLS, Postgres can only use leakproof
    # operators as index conditions. Range `&&` is not leakproof; timestamp
    # comparisons are. Queries narrow on starts_at via the btree indexes below,
    # then apply `during &&` to the few rows left.
    starts_at: Mapped[datetime] = mapped_column(Computed("lower(during)", persisted=True))
    status: Mapped[BookingStatus] = mapped_column(
        text_enum(BookingStatus, "booking_status"), default=BookingStatus.CONFIRMED
    )
    source: Mapped[BookingSource] = mapped_column(text_enum(BookingSource, "booking_source"))
    cancelled_at: Mapped[datetime | None]
    notes: Mapped[str | None]
    # Who this booking is for. A family can share one phone number, and so one customer record.
    # Empty if they never said; the customer's own name is shown then.
    customer_name: Mapped[str | None]

    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        _staff_fk(),
        ForeignKeyConstraint(["tenant_id", "service_id"], ["services.tenant_id", "services.id"]),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        ForeignKeyConstraint(["tenant_id", "call_id"], ["calls.tenant_id", "calls.id"]),
        _bounded("during"),
        CheckConstraint(
            "(status = 'cancelled') = (cancelled_at IS NOT NULL)", name="cancelled_at_matches"
        ),
        CheckConstraint(
            f"upper(during) - lower(during) <= {_MAX_DURATION_SQL}",
            name="max_duration",
        ),
        # The double-booking guarantee: Postgres rejects any confirmed booking whose
        # time overlaps another confirmed booking for the same staff member, even
        # under concurrent transactions (SQLSTATE 23P01). tenant_id is redundant for
        # correctness (staff ids are unique) but keeps a forged cross-tenant insert
        # from learning another tenant's busy times: it fails on the FK instead.
        ExcludeConstraint(
            ("tenant_id", "="),
            ("staff_id", "="),
            ("during", "&&"),
            using="gist",
            where="status = 'confirmed'",
            name="ex_bookings_staff_no_overlap",
        ),
        Index(None, "tenant_id", "staff_id", "starts_at"),  # availability, staff schedule
        Index(None, "tenant_id", "starts_at"),  # dashboard day/week views
        Index(None, "tenant_id", "customer_id"),
    )


class SlotHold(IdMixin, TenantMixin, CreatedAtMixin, Base):
    """A short reservation taken when the agent offers a slot to a caller.

    Expired holds stop blocking once deleted; the hold service removes
    overlapping expired holds in the same transaction before inserting.
    """

    __tablename__ = "slot_holds"

    staff_id: Mapped[uuid.UUID]
    service_id: Mapped[uuid.UUID]
    call_id: Mapped[uuid.UUID]
    customer_id: Mapped[uuid.UUID | None]
    during: Mapped[Range[datetime]] = mapped_column(TSTZRANGE)
    expires_at: Mapped[datetime]

    __table_args__ = (
        _staff_fk(ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["tenant_id", "service_id"], ["services.tenant_id", "services.id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "call_id"], ["calls.tenant_id", "calls.id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        _bounded("during"),
        CheckConstraint("expires_at > created_at", name="expires_after_created"),
        # Two callers can never hold the same staff time at once.
        ExcludeConstraint(
            ("tenant_id", "="),
            ("staff_id", "="),
            ("during", "&&"),
            using="gist",
            name="ex_slot_holds_staff_no_overlap",
        ),
        Index(None, "expires_at"),
    )


class BookingChangeRequest(IdMixin, TenantMixin, CreatedAtMixin, Base):
    """A staff member asking to cancel or move their booking.

    The booking does not change, and its new time is not reserved, until an owner
    or manager approves. Approval re-checks every booking rule at that moment.
    """

    __tablename__ = "booking_change_requests"

    booking_id: Mapped[uuid.UUID]
    kind: Mapped[ChangeRequestKind] = mapped_column(
        text_enum(ChangeRequestKind, "change_request_kind")
    )
    status: Mapped[ChangeRequestStatus] = mapped_column(
        text_enum(ChangeRequestStatus, "change_request_status"),
        default=ChangeRequestStatus.PENDING,
    )
    new_start: Mapped[datetime | None]  # required for a reschedule; the length stays the same
    reason: Mapped[str | None]
    requested_by: Mapped[uuid.UUID]
    decided_by: Mapped[uuid.UUID | None]  # empty if closed automatically, not by a person
    decided_at: Mapped[datetime | None]
    decision_note: Mapped[str | None]

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "booking_id"], ["bookings.tenant_id", "bookings.id"]),
        ForeignKeyConstraint(["tenant_id", "requested_by"], ["users.tenant_id", "users.id"]),
        ForeignKeyConstraint(["tenant_id", "decided_by"], ["users.tenant_id", "users.id"]),
        CheckConstraint(
            "(kind = 'reschedule') = (new_start IS NOT NULL)", name="new_start_matches_kind"
        ),
        CheckConstraint("(status = 'pending') = (decided_at IS NULL)", name="decided_at_matches"),
        # At most one open request per booking, even under simultaneous submissions.
        Index(
            "uq_booking_change_requests_one_pending",
            "tenant_id",
            "booking_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index(None, "tenant_id", "created_at"),
        Index(None, "tenant_id", "requested_by"),
    )
