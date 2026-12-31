import uuid
from collections import defaultdict
from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    ColumnElement,
    DateTime,
    Select,
    and_,
    delete,
    exists,
    func,
    literal,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from receptionist.core.db import (
    DEADLOCK_DETECTED,
    EXCLUSION_VIOLATION,
    FOREIGN_KEY_VIOLATION,
    QUERY_CANCELED,
    UNIQUE_VIOLATION,
    sqlstate,
)
from receptionist.core.errors import (
    ChangeRequestPendingError,
    ConflictError,
    NotFoundError,
    SlotBusyError,
    SlotTakenError,
)
from receptionist.modules.scheduling.models import (
    MAX_BOOKING_DURATION,
    Booking,
    BookingChangeRequest,
    BookingStatus,
    ChangeRequestStatus,
    SlotHold,
    TimeOff,
    WorkingHours,
)
from receptionist.modules.scheduling.slots import Interval

_CONTENTION = {DEADLOCK_DETECTED, QUERY_CANCELED}


def _window(start: datetime, end: datetime) -> ColumnElement[Any]:
    # Typed binds: left to infer, a datetime would be sent as "timestamp without time zone".
    timezone_aware = DateTime(timezone=True)
    return func.tstzrange(literal(start, timezone_aware), literal(end, timezone_aware))


def _overlapping_bookings(start: datetime, end: datetime) -> tuple[ColumnElement[bool], ...]:
    """Conditions selecting bookings that overlap [start, end).

    Under RLS only leakproof operators can be index conditions, and range `&&` is
    not one. The starts_at bounds do the narrowing through the btree indexes (no
    booking overlapping the window can start earlier than the longest booking
    allows); `&&` is then the exact check on the few rows left.
    """
    return (
        Booking.starts_at >= start - MAX_BOOKING_DURATION,
        Booking.starts_at < end,
        Booking.during.op("&&")(_window(start, end)),
    )


def confirmed_bookings_statement(
    staff_ids: Collection[uuid.UUID], start: datetime, end: datetime
) -> Select[tuple[uuid.UUID, Range[datetime]]]:
    """The availability hot path. tests/integration/test_query_plans.py EXPLAINs this one."""
    return select(Booking.staff_id, Booking.during).where(
        Booking.staff_id.in_(staff_ids),
        Booking.status == BookingStatus.CONFIRMED,
        *_overlapping_bookings(start, end),
    )


def _interval(during: Range[datetime]) -> Interval:
    assert during.lower is not None  # noqa: S101  # guaranteed by a CHECK constraint
    assert during.upper is not None  # noqa: S101
    return Interval(during.lower.astimezone(UTC), during.upper.astimezone(UTC))


class SchedulingRepository:
    """All queries run under RLS, so they only ever see the current tenant's rows."""

    def __init__(self, session: AsyncSession, tenant_id: uuid.UUID) -> None:
        self._session = session
        self._tenant_id = tenant_id

    # --- Working hours and time off -------------------------------------------

    async def shifts_for(self, staff_ids: Collection[uuid.UUID]) -> Sequence[WorkingHours]:
        statement = (
            select(WorkingHours)
            .where(WorkingHours.staff_id.in_(staff_ids))
            .order_by(WorkingHours.weekday, WorkingHours.start_time)
        )
        return (await self._session.scalars(statement)).all()

    async def replace_shifts(self, staff_id: uuid.UUID, shifts: Sequence[WorkingHours]) -> None:
        await self._session.execute(delete(WorkingHours).where(WorkingHours.staff_id == staff_id))
        self._session.add_all(shifts)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            if sqlstate(exc) == UNIQUE_VIOLATION:
                raise ConflictError("These working hours were changed at the same time.") from exc
            raise

    async def upcoming_time_off(self, staff_id: uuid.UUID, now: datetime) -> Sequence[TimeOff]:
        statement = (
            select(TimeOff)
            .where(TimeOff.staff_id == staff_id, func.upper(TimeOff.during) > now)
            .order_by(TimeOff.during)
        )
        return (await self._session.scalars(statement)).all()

    async def add_time_off(self, row: TimeOff) -> None:
        self._session.add(row)
        await self._session.flush()

    async def delete_time_off(self, staff_id: uuid.UUID, time_off_id: uuid.UUID) -> bool:
        deleted = await self._session.scalar(
            delete(TimeOff)
            .where(TimeOff.id == time_off_id, TimeOff.staff_id == staff_id)
            .returning(TimeOff.id)
        )
        return deleted is not None

    async def time_off_overlapping(
        self, start: datetime, end: datetime, staff_id: uuid.UUID | None = None
    ) -> Sequence[TimeOff]:
        """Time off that touches [start, end), for one staff member or everyone."""
        statement = select(TimeOff).where(TimeOff.during.op("&&")(_window(start, end)))
        if staff_id is not None:
            statement = statement.where(TimeOff.staff_id == staff_id)
        return (await self._session.scalars(statement.order_by(TimeOff.during))).all()

    async def has_time_off(self, staff_id: uuid.UUID, start: datetime, end: datetime) -> bool:
        return bool(
            await self._session.scalar(
                select(
                    exists().where(
                        TimeOff.staff_id == staff_id,
                        TimeOff.during.op("&&")(_window(start, end)),
                    )
                )
            )
        )

    async def has_live_hold(
        self,
        staff_id: uuid.UUID,
        start: datetime,
        end: datetime,
        *,
        ignoring_call: uuid.UUID | None = None,
    ) -> bool:
        conditions = [
            SlotHold.staff_id == staff_id,
            SlotHold.expires_at > func.now(),
            SlotHold.during.op("&&")(_window(start, end)),
        ]
        if ignoring_call is not None:
            conditions.append(SlotHold.call_id != ignoring_call)
        return bool(await self._session.scalar(select(exists().where(*conditions))))

    async def busy_by_staff(
        self,
        staff_ids: Collection[uuid.UUID],
        start: datetime,
        end: datetime,
        *,
        ignoring_call: uuid.UUID | None = None,
    ) -> dict[uuid.UUID, list[Interval]]:
        """Everything that blocks a slot: confirmed bookings, live holds and time off."""
        window = _window(start, end)
        holds = select(SlotHold.staff_id, SlotHold.during).where(
            SlotHold.staff_id.in_(staff_ids),
            SlotHold.expires_at > func.now(),
            SlotHold.during.op("&&")(window),
        )
        if ignoring_call is not None:
            holds = holds.where(SlotHold.call_id != ignoring_call)
        statements: list[Select[tuple[uuid.UUID, Range[datetime]]]] = [
            confirmed_bookings_statement(staff_ids, start, end),
            holds,
            select(TimeOff.staff_id, TimeOff.during).where(
                TimeOff.staff_id.in_(staff_ids), TimeOff.during.op("&&")(window)
            ),
        ]
        busy: dict[uuid.UUID, list[Interval]] = defaultdict(list)
        for statement in statements:
            for staff_id, during in (await self._session.execute(statement)).all():
                busy[staff_id].append(_interval(during))
        return busy

    # --- Bookings -------------------------------------------------------------

    async def lock_staff_calendar(self, staff_id: uuid.UUID) -> None:
        """Make writers for one staff member take turns until this transaction ends.

        An exclusion constraint inserts first and checks afterwards, so simultaneous
        writers can end up waiting on each other's uncommitted rows: Postgres then
        kills them with deadlock errors or statement timeouts, and possibly nobody
        gets the slot. Queueing here means the first writer wins and the next gets a
        clean overlap error within milliseconds. The constraint remains the actual
        guarantee; this lock only makes losing fast and predictable. A hash collision
        merely makes two staff members share a queue.
        """
        try:
            await self._session.execute(
                select(func.pg_advisory_xact_lock(func.hashtextextended(str(staff_id), 0)))
            )
        except DBAPIError as exc:
            if sqlstate(exc) in _CONTENTION:
                raise SlotBusyError from exc
            raise

    async def _flush_booking(self, booking: Booking) -> None:
        """Write a booking, turning database rejections into the errors callers branch on."""
        try:
            await self._session.flush()
        except DBAPIError as exc:
            state = sqlstate(exc)
            if state == EXCLUSION_VIOLATION:
                raise SlotTakenError from exc
            if state == FOREIGN_KEY_VIOLATION:
                raise NotFoundError("A referenced record no longer exists.") from exc
            if state in _CONTENTION:
                raise SlotBusyError from exc
            raise
        # updated_at and starts_at are computed by the database.
        await self._session.refresh(booking)

    async def add_booking(self, booking: Booking) -> None:
        self._session.add(booking)
        await self._flush_booking(booking)

    async def save_booking(self, booking: Booking) -> None:
        await self._flush_booking(booking)

    async def get_bookings(self, booking_ids: list[uuid.UUID]) -> Sequence[Booking]:
        if not booking_ids:
            return []
        rows = await self._session.scalars(select(Booking).where(Booking.id.in_(booking_ids)))
        return rows.all()

    async def lock_booking(self, booking_id: uuid.UUID) -> Booking | None:
        """Load a booking and hold its row lock, so a reschedule and a cancel cannot interleave."""
        booking: Booking | None = await self._session.scalar(
            select(Booking).where(Booking.id == booking_id).with_for_update()
        )
        return booking

    async def list_bookings(
        self,
        start: datetime,
        end: datetime,
        *,
        staff_id: uuid.UUID | None,
        status: BookingStatus | None,
        limit: int,
    ) -> Sequence[Booking]:
        statement = (
            select(Booking)
            .where(*_overlapping_bookings(start, end))
            .order_by(Booking.starts_at, Booking.id)
            .limit(limit)
        )
        if staff_id is not None:
            statement = statement.where(Booking.staff_id == staff_id)
        if status is not None:
            statement = statement.where(Booking.status == status)
        return (await self._session.scalars(statement)).all()

    # --- Change requests ------------------------------------------------------

    async def add_change_request(self, row: BookingChangeRequest) -> None:
        self._session.add(row)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            if sqlstate(exc) == UNIQUE_VIOLATION:
                raise ChangeRequestPendingError from exc
            raise

    async def get_change_request(self, request_id: uuid.UUID) -> BookingChangeRequest | None:
        row: BookingChangeRequest | None = await self._session.scalar(
            select(BookingChangeRequest).where(BookingChangeRequest.id == request_id)
        )
        return row

    async def lock_change_request(self, request_id: uuid.UUID) -> BookingChangeRequest | None:
        """Load the current state and hold the row, so two people cannot both decide it."""
        row: BookingChangeRequest | None = await self._session.scalar(
            select(BookingChangeRequest)
            .where(BookingChangeRequest.id == request_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return row

    async def list_change_requests(
        self,
        *,
        status: ChangeRequestStatus | None,
        requested_by: uuid.UUID | None,
        limit: int,
    ) -> Sequence[BookingChangeRequest]:
        statement = (
            select(BookingChangeRequest)
            .order_by(BookingChangeRequest.created_at, BookingChangeRequest.id)
            .limit(limit)
        )
        if status is not None:
            statement = statement.where(BookingChangeRequest.status == status)
        if requested_by is not None:
            statement = statement.where(BookingChangeRequest.requested_by == requested_by)
        return (await self._session.scalars(statement)).all()

    async def close_pending_requests(self, booking_id: uuid.UUID, now: datetime, note: str) -> None:
        await self._session.execute(
            update(BookingChangeRequest)
            .where(
                BookingChangeRequest.booking_id == booking_id,
                BookingChangeRequest.status == ChangeRequestStatus.PENDING,
            )
            .values(status=ChangeRequestStatus.REJECTED, decided_at=now, decision_note=note)
        )

    # --- Slot holds -----------------------------------------------------------

    async def has_confirmed_booking(
        self,
        staff_id: uuid.UUID,
        start: datetime,
        end: datetime,
        *,
        ignoring: uuid.UUID | None = None,
    ) -> bool:
        conditions = [
            Booking.staff_id == staff_id,
            Booking.status == BookingStatus.CONFIRMED,
            *_overlapping_bookings(start, end),
        ]
        if ignoring is not None:
            conditions.append(Booking.id != ignoring)
        return bool(await self._session.scalar(select(exists().where(*conditions))))

    async def clear_replaceable_holds(
        self, staff_id: uuid.UUID, start: datetime, end: datetime, call_id: uuid.UUID
    ) -> None:
        """Remove overlapping holds that must not block: expired ones, and this call's own."""
        await self._session.execute(
            delete(SlotHold).where(
                SlotHold.staff_id == staff_id,
                SlotHold.during.op("&&")(_window(start, end)),
                or_(SlotHold.expires_at <= func.now(), SlotHold.call_id == call_id),
            )
        )

    async def add_hold(self, hold: SlotHold) -> None:
        self._session.add(hold)
        try:
            await self._session.flush()
        except DBAPIError as exc:
            state = sqlstate(exc)
            if state == EXCLUSION_VIOLATION:
                raise SlotTakenError("Another caller is holding that time.") from exc
            if state == FOREIGN_KEY_VIOLATION:
                raise NotFoundError("A referenced record no longer exists.") from exc
            if state in _CONTENTION:
                raise SlotBusyError from exc
            raise
        await self._session.refresh(hold)

    async def get_hold(self, hold_id: uuid.UUID) -> SlotHold | None:
        hold: SlotHold | None = await self._session.scalar(
            select(SlotHold).where(SlotHold.id == hold_id)
        )
        return hold

    async def lock_live_hold(self, hold_id: uuid.UUID, call_id: uuid.UUID) -> SlotHold | None:
        """The hold, if it is still live and belongs to this call. Uses the database clock."""
        hold: SlotHold | None = await self._session.scalar(
            select(SlotHold)
            .where(
                SlotHold.id == hold_id,
                SlotHold.call_id == call_id,
                SlotHold.expires_at > func.now(),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return hold

    async def delete_hold(self, hold: SlotHold) -> None:
        await self._session.delete(hold)
        await self._session.flush()

    async def delete_call_holds(self, call_id: uuid.UUID, hold_id: uuid.UUID | None = None) -> int:
        statement = delete(SlotHold).where(SlotHold.call_id == call_id)
        if hold_id is not None:
            statement = statement.where(SlotHold.id == hold_id)
        removed = await self._session.scalars(statement.returning(SlotHold.id))
        return len(removed.all())

    async def live_hold_for_call(self, call_id: uuid.UUID) -> SlotHold | None:
        hold: SlotHold | None = await self._session.scalar(
            select(SlotHold)
            .where(SlotHold.call_id == call_id, SlotHold.expires_at > func.now())
            .order_by(SlotHold.created_at.desc())
            .limit(1)
        )
        return hold

    async def delete_other_call_holds(self, call_id: uuid.UUID, keep_hold_id: uuid.UUID) -> None:
        await self._session.execute(
            delete(SlotHold).where(SlotHold.call_id == call_id, SlotHold.id != keep_hold_id)
        )

    async def upcoming_for_customer(
        self, customer_id: uuid.UUID, now: datetime, limit: int
    ) -> Sequence[Booking]:
        statement = (
            select(Booking)
            .where(
                Booking.customer_id == customer_id,
                Booking.status == BookingStatus.CONFIRMED,
                Booking.starts_at >= now,
            )
            .order_by(Booking.starts_at)
            .limit(limit)
        )
        return (await self._session.scalars(statement)).all()

    async def count_visits(self, customer_id: uuid.UUID, before: datetime) -> int:
        """Confirmed appointments this customer had that started before `before`."""
        statement = select(func.count()).where(
            Booking.customer_id == customer_id,
            Booking.status == BookingStatus.CONFIRMED,
            Booking.starts_at < before,
        )
        return int(await self._session.scalar(statement) or 0)

    async def earlier_visit_counts(
        self, booking_ids: Collection[uuid.UUID], now: datetime
    ) -> dict[uuid.UUID, int]:
        """For each booking, its customer's confirmed appointments that had already happened.

        "Already happened" means before both this booking and `now`, so a second future
        booking doesn't count the first as a visit, and a customer's first visit stays "new"
        when it is looked at later.
        """
        if not booking_ids:
            return {}
        this = aliased(Booking)
        earlier = aliased(Booking)
        statement = (
            select(this.id, func.count(earlier.id))
            .select_from(this)
            .outerjoin(
                earlier,
                and_(
                    earlier.tenant_id == this.tenant_id,
                    earlier.customer_id == this.customer_id,
                    earlier.status == BookingStatus.CONFIRMED,
                    earlier.starts_at < func.least(this.starts_at, now),
                ),
            )
            .where(this.id.in_(list(booking_ids)))
            .group_by(this.id)
        )
        return {row[0]: int(row[1]) for row in await self._session.execute(statement)}


async def expire_all_tenants_holds(session: AsyncSession) -> int:
    """Runs without tenant context, through a SECURITY DEFINER function."""
    removed: int | None = await session.scalar(text("SELECT expire_slot_holds()"))
    return removed or 0
