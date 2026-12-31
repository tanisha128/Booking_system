"""Every booking rule lives here. The REST API and the agent's tools both call this class."""

import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.ext.asyncio import AsyncSession

from receptionist.core.errors import (
    BookingNotActiveError,
    ChangeRequestClosedError,
    ForbiddenError,
    HoldExpiredError,
    InvalidRequestError,
    NotFoundError,
    OutsideHoursError,
    SlotInPastError,
    SlotTakenError,
)
from receptionist.core.idempotency import claim_key, request_fingerprint, store_response
from receptionist.modules.catalog.service import CatalogService
from receptionist.modules.customers.schemas import CustomerInput
from receptionist.modules.customers.service import CustomerService
from receptionist.modules.messaging.models import MessageKind
from receptionist.modules.messaging.service import MessagingService
from receptionist.modules.scheduling.models import (
    Booking,
    BookingChangeRequest,
    BookingSource,
    BookingStatus,
    ChangeRequestKind,
    ChangeRequestStatus,
    SlotHold,
    TimeOff,
    WorkingHours,
)
from receptionist.modules.scheduling.repository import (
    SchedulingRepository,
    expire_all_tenants_holds,
)
from receptionist.modules.scheduling.schemas import (
    AvailabilityRead,
    BookingCreate,
    BookingListItem,
    BookingRead,
    BookingReschedule,
    ChangeRequestCreate,
    ChangeRequestListItem,
    ChangeRequestRead,
    Shift,
    ShiftRead,
    Slot,
    SlotHoldRead,
    TimeOffCreate,
    TimeOffRead,
    WeeklyHoursRead,
)
from receptionist.modules.scheduling.slots import Interval, free_slot_starts, shift_on_day
from receptionist.modules.tenancy.service import TenancyService

MAX_LISTING_WINDOW = timedelta(days=62)
# How far ahead "back on <day>" looks; past it, a caller only hears that the staff member is away.
AWAY_LOOKAHEAD_DAYS = 28
SLOT_HOLD_TTL = timedelta(minutes=2)

_CREATE_SCOPE = "booking.create"
_RESCHEDULE_SCOPE = "booking.reschedule"
_CANCEL_SCOPE = "booking.cancel"
_CONFIRM_HOLD_SCOPE = "booking.confirm_hold"


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Away:
    """A staff member on leave all day: the first day after it they work again, if soon."""

    back_on: date | None


def _interval_of(row: TimeOff) -> Interval:
    read = TimeOffRead.from_model(row)
    return Interval(read.start, read.end)


async def sweep_expired_holds(session: AsyncSession) -> int:
    """Delete expired holds across all tenants; the worker calls this on a schedule."""
    return await expire_all_tenants_holds(session)


class SchedulingService:
    def __init__(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._now = now
        self._repository = SchedulingRepository(session, tenant_id)
        self._catalog = CatalogService(session, tenant_id)
        self._customers = CustomerService(session, tenant_id)
        self._tenancy = TenancyService(session, tenant_id)
        # The patient's text is queued in the same transaction as the change it is about.
        self._messages = MessagingService(session, tenant_id, now)

    # --- Working hours and time off -------------------------------------------

    async def get_hours(self, staff_id: uuid.UUID) -> WeeklyHoursRead:
        await self._catalog.ensure_staff_exists(staff_id)
        rows = await self._repository.shifts_for([staff_id])
        return WeeklyHoursRead(
            staff_id=staff_id, shifts=[ShiftRead.model_validate(row) for row in rows]
        )

    async def replace_hours(self, staff_id: uuid.UUID, shifts: Sequence[Shift]) -> WeeklyHoursRead:
        await self._catalog.ensure_staff_exists(staff_id)
        rows = [
            WorkingHours(tenant_id=self._tenant_id, staff_id=staff_id, **shift.model_dump())
            for shift in shifts
        ]
        await self._repository.replace_shifts(staff_id, rows)
        return await self.get_hours(staff_id)

    async def list_time_off(self, staff_id: uuid.UUID) -> list[TimeOffRead]:
        await self._catalog.ensure_staff_exists(staff_id)
        rows = await self._repository.upcoming_time_off(staff_id, self._now())
        return [TimeOffRead.from_model(row) for row in rows]

    async def add_time_off(self, staff_id: uuid.UUID, request: TimeOffCreate) -> TimeOffRead:
        await self._catalog.ensure_staff_exists(staff_id)
        row = TimeOff(
            tenant_id=self._tenant_id,
            staff_id=staff_id,
            during=Range(request.start, request.end, bounds="[)"),
            reason=request.reason,
        )
        await self._repository.add_time_off(row)
        return TimeOffRead.from_model(row)

    async def time_off_between(
        self, start: datetime, end: datetime, *, staff_id: uuid.UUID | None = None
    ) -> list[TimeOffRead]:
        """Everyone's time off that touches [start, end): what a calendar of those days shows."""
        if end <= start:
            raise InvalidRequestError("end must be after start.")
        if end - start > MAX_LISTING_WINDOW:
            raise InvalidRequestError(f"The window cannot exceed {MAX_LISTING_WINDOW.days} days.")
        rows = await self._repository.time_off_overlapping(start, end, staff_id)
        return [TimeOffRead.from_model(row) for row in rows]

    async def away_on(self, staff_id: uuid.UUID, day: date) -> Away | None:
        """Whether time off takes up all of a staff member's working hours on `day`.

        None when they work that day, even partly, or don't work that day anyway (then the
        clinic is simply closed for them, which isn't being away).
        """
        timezone = await self._tenancy.timezone()
        rows = await self._repository.shifts_for([staff_id])

        def shifts_on(when: date) -> list[Interval]:
            return [
                shift_on_day(when, row.start_time, row.end_time, timezone)
                for row in rows
                if row.weekday == when.isoweekday()
            ]

        todays = shifts_on(day)
        if not todays:
            return None
        horizon = day + timedelta(days=AWAY_LOOKAHEAD_DAYS + 1)
        leave = [
            _interval_of(row)
            for row in await self._repository.time_off_overlapping(
                min(shift.start for shift in todays),
                datetime.combine(horizon, time(), timezone).astimezone(UTC),
                staff_id,
            )
        ]

        def off(shift: Interval) -> bool:
            return any(away.contains(shift) for away in leave)

        if not all(off(shift) for shift in todays):
            return None
        for offset in range(1, AWAY_LOOKAHEAD_DAYS + 1):
            later = day + timedelta(days=offset)
            working = shifts_on(later)
            if working and not all(off(shift) for shift in working):
                return Away(back_on=later)
        return Away(back_on=None)

    async def remove_time_off(self, staff_id: uuid.UUID, time_off_id: uuid.UUID) -> None:
        if not await self._repository.delete_time_off(staff_id, time_off_id):
            raise NotFoundError("Time off not found.")

    # --- Availability ---------------------------------------------------------

    async def availability(
        self,
        service_id: uuid.UUID,
        first_day: date,
        days: int = 1,
        staff_id: uuid.UUID | None = None,
        *,
        ignoring_call: uuid.UUID | None = None,
    ) -> AvailabilityRead:
        """Free slots for a service, on consecutive tenant-local calendar days.

        A call's own hold isn't in its way, so it can be left out with `ignoring_call`.
        """
        timezone = await self._tenancy.timezone()
        service = await self._catalog.get_bookable_service(service_id)
        if staff_id is not None:
            await self._catalog.ensure_staff_exists(staff_id)
        staff_ids = await self._catalog.staff_offering(service_id, staff_id)
        duration = timedelta(minutes=service.duration_minutes)
        slots = await self._find_slots(
            staff_ids, first_day, days, duration, timezone, ignoring_call
        )
        return AvailabilityRead(
            timezone=timezone.key,
            first_day=first_day,
            days=days,
            duration_minutes=service.duration_minutes,
            slots=slots,
        )

    async def _find_slots(
        self,
        staff_ids: Sequence[uuid.UUID],
        first_day: date,
        days: int,
        duration: timedelta,
        timezone: ZoneInfo,
        ignoring_call: uuid.UUID | None = None,
    ) -> list[Slot]:
        if not staff_ids:
            return []
        window_start = datetime.combine(first_day, time.min, timezone).astimezone(UTC)
        last_day = first_day + timedelta(days=days)
        window_end = datetime.combine(last_day, time.min, timezone).astimezone(UTC)
        busy = await self._repository.busy_by_staff(
            staff_ids, window_start, window_end, ignoring_call=ignoring_call
        )

        shifts_by_staff: dict[uuid.UUID, list[Interval]] = {staff_id: [] for staff_id in staff_ids}
        for row in await self._repository.shifts_for(staff_ids):
            for offset in range(days):
                day = first_day + timedelta(days=offset)
                if day.isoweekday() == row.weekday:
                    shifts_by_staff[row.staff_id].append(
                        shift_on_day(day, row.start_time, row.end_time, timezone)
                    )

        now = self._now()
        slots = [
            Slot(staff_id=staff_id, start=start, end=start + duration)
            for staff_id, shifts in shifts_by_staff.items()
            for start in free_slot_starts(shifts, busy.get(staff_id, []), duration, now)
        ]
        return sorted(slots, key=lambda slot: (slot.start, str(slot.staff_id)))

    async def is_taken(
        self,
        service_id: uuid.UUID,
        start: datetime,
        staff_id: uuid.UUID | None = None,
        *,
        ignoring_call: uuid.UUID | None = None,
    ) -> bool:
        """Is a booking or another call's hold the only thing in the way of this time?

        False when it is past, outside working hours or during time off, so a caller is
        never told that somebody has booked a time the clinic is simply closed.
        """
        service = await self._catalog.get_bookable_service(service_id)
        slot_start = start.astimezone(UTC)
        slot = Interval(slot_start, slot_start + timedelta(minutes=service.duration_minutes))
        for member in await self._catalog.staff_offering(service_id, staff_id):
            try:
                await self._ensure_working(member, slot)
            except (SlotInPastError, OutsideHoursError):
                continue
            if await self._repository.has_confirmed_booking(
                member, slot.start, slot.end
            ) or await self._repository.has_live_hold(
                member, slot.start, slot.end, ignoring_call=ignoring_call
            ):
                return True
        return False

    # --- Booking rules --------------------------------------------------------

    async def _ensure_bookable(self, staff_id: uuid.UUID, slot: Interval) -> None:
        """Rules with helpful error codes. The exclusion constraint remains the real guarantee."""
        await self._ensure_working(staff_id, slot)
        if await self._repository.has_live_hold(staff_id, slot.start, slot.end):
            raise SlotTakenError("Another caller is holding that time.")

    async def _ensure_working(self, staff_id: uuid.UUID, slot: Interval) -> None:
        if slot.start < self._now():
            raise SlotInPastError
        timezone = await self._tenancy.timezone()
        local_day = slot.start.astimezone(timezone).date()
        shifts = [
            shift_on_day(local_day, row.start_time, row.end_time, timezone)
            for row in await self._repository.shifts_for([staff_id])
            if row.weekday == local_day.isoweekday()
        ]
        if not any(shift.contains(slot) for shift in shifts):
            raise OutsideHoursError
        if await self._repository.has_time_off(staff_id, slot.start, slot.end):
            raise OutsideHoursError("The staff member is away at that time.")

    async def _idempotent(
        self,
        scope: str,
        key: str | None,
        request: dict[str, Any],
        action: Callable[[], Awaitable[BookingRead]],
    ) -> BookingRead:
        """Run `action` once per key. A failed action rolls back its claim, so retries re-run."""
        if key is None:
            return await action()
        fingerprint = request_fingerprint(request)
        stored = await claim_key(self._session, self._tenant_id, scope, key, fingerprint)
        if stored is not None:
            return BookingRead.model_validate(stored)
        result = await action()
        response = result.model_dump(mode="json")
        await store_response(self._session, self._tenant_id, scope, key, response)
        return result

    async def _load_for_change(self, booking_id: uuid.UUID) -> Booking:
        booking = await self._repository.lock_booking(booking_id)
        if booking is None:
            raise NotFoundError("Booking not found.")
        return booking

    async def create_booking(
        self,
        request: BookingCreate,
        *,
        source: BookingSource,
        call_id: uuid.UUID | None = None,
        idempotency_key: str | None = None,
    ) -> BookingRead:
        async def create() -> BookingRead:
            service = await self._catalog.get_bookable_service(request.service_id)
            await self._catalog.ensure_staff_offers(request.staff_id, request.service_id)
            start = request.start.astimezone(UTC)
            end = start + timedelta(minutes=service.duration_minutes)
            # Lock before checking, so a hold and a booking cannot both pass the checks.
            await self._repository.lock_staff_calendar(request.staff_id)
            await self._ensure_bookable(request.staff_id, Interval(start, end))
            customer = await self._customers.get_or_create(request.customer)
            booking = Booking(
                tenant_id=self._tenant_id,
                staff_id=request.staff_id,
                service_id=request.service_id,
                customer_id=customer.id,
                call_id=call_id,
                during=Range(start, end, bounds="[)"),
                source=source,
                notes=request.notes,
                customer_name=customer.name,
            )
            await self._repository.add_booking(booking)
            created = BookingRead.from_model(booking)
            await self._messages.booking_changed(created, MessageKind.BOOKING_CONFIRMED)
            return created

        fingerprint = {
            **request.model_dump(mode="json"),
            "source": source.value,
            "call_id": str(call_id),
        }
        return await self._idempotent(_CREATE_SCOPE, idempotency_key, fingerprint, create)

    async def reschedule_booking(
        self,
        booking_id: uuid.UUID,
        request: BookingReschedule,
        *,
        idempotency_key: str | None = None,
    ) -> BookingRead:
        async def reschedule() -> BookingRead:
            booking = await self._load_for_change(booking_id)
            if booking.status is not BookingStatus.CONFIRMED:
                raise BookingNotActiveError
            staff_id = request.staff_id or booking.staff_id
            await self._catalog.ensure_staff_offers(staff_id, booking.service_id)
            current = BookingRead.from_model(booking)
            start = request.start.astimezone(UTC)
            end = start + (current.end - current.start)
            await self._repository.lock_staff_calendar(staff_id)
            await self._ensure_bookable(staff_id, Interval(start, end))
            booking.staff_id = staff_id
            booking.during = Range(start, end, bounds="[)")
            await self._repository.save_booking(booking)
            moved = BookingRead.from_model(booking)
            await self._messages.booking_changed(moved, MessageKind.BOOKING_MOVED)
            return moved

        fingerprint = {"booking_id": str(booking_id), **request.model_dump(mode="json")}
        return await self._idempotent(_RESCHEDULE_SCOPE, idempotency_key, fingerprint, reschedule)

    async def cancel_booking(
        self, booking_id: uuid.UUID, *, idempotency_key: str | None = None
    ) -> BookingRead:
        """Cancelling twice is harmless: the second call returns the same cancelled booking."""

        async def cancel() -> BookingRead:
            booking = await self._load_for_change(booking_id)
            if booking.status is not BookingStatus.CANCELLED:
                booking.status = BookingStatus.CANCELLED
                booking.cancelled_at = self._now()
                await self._repository.save_booking(booking)
                await self._repository.close_pending_requests(
                    booking_id, self._now(), "The booking was cancelled."
                )
                cancelled = BookingRead.from_model(booking)
                await self._messages.booking_changed(cancelled, MessageKind.BOOKING_CANCELLED)
                return cancelled
            return BookingRead.from_model(booking)

        fingerprint = {"booking_id": str(booking_id)}
        return await self._idempotent(_CANCEL_SCOPE, idempotency_key, fingerprint, cancel)

    async def list_bookings(
        self,
        start: datetime,
        end: datetime,
        *,
        staff_id: uuid.UUID | None = None,
        status: BookingStatus | None = None,
        limit: int = 200,
    ) -> list[BookingRead]:
        if end <= start:
            raise InvalidRequestError("end must be after start.")
        if end - start > MAX_LISTING_WINDOW:
            raise InvalidRequestError(f"The window cannot exceed {MAX_LISTING_WINDOW.days} days.")
        rows = await self._repository.list_bookings(
            start, end, staff_id=staff_id, status=status, limit=limit
        )
        return [BookingRead.from_model(row) for row in rows]

    async def with_customers(self, bookings: list[BookingRead]) -> list[BookingListItem]:
        customers = await self._customers.get_many([booking.customer_id for booking in bookings])
        visits = await self._repository.earlier_visit_counts(
            [booking.id for booking in bookings], self._now()
        )
        return [
            BookingListItem(
                **booking.model_dump(exclude={"customer_name"}),
                customer_name=booking.customer_name or customers[booking.customer_id].name,
                customer_phone=customers[booking.customer_id].phone_e164,
                previous_visits=visits.get(booking.id, 0),
            )
            for booking in bookings
        ]

    # --- Change requests: staff ask, an owner or manager decides ---------------

    async def request_change(
        self,
        booking_id: uuid.UUID,
        request: ChangeRequestCreate,
        *,
        requested_by: uuid.UUID,
        staff_id: uuid.UUID,
    ) -> ChangeRequestRead:
        """Record a request. Nothing about the booking changes until it is approved."""
        booking = await self._load_for_change(booking_id)
        if booking.staff_id != staff_id:
            raise ForbiddenError("You can only request changes to your own bookings.")
        if booking.status is not BookingStatus.CONFIRMED:
            raise BookingNotActiveError
        new_start = request.start.astimezone(UTC) if request.start else None
        if new_start is not None:
            # Tell staff now if the time could never work. Whether it is still free is
            # decided at approval, because a request does not reserve the slot.
            current = BookingRead.from_model(booking)
            length = current.end - current.start
            await self._ensure_bookable(staff_id, Interval(new_start, new_start + length))
        row = BookingChangeRequest(
            tenant_id=self._tenant_id,
            booking_id=booking_id,
            kind=request.kind,
            new_start=new_start,
            reason=request.reason,
            requested_by=requested_by,
        )
        await self._repository.add_change_request(row)
        return ChangeRequestRead.model_validate(row)

    async def _lock_pending_request(self, request_id: uuid.UUID) -> BookingChangeRequest:
        row = await self._repository.lock_change_request(request_id)
        if row is None:
            raise NotFoundError("Change request not found.")
        if row.status is not ChangeRequestStatus.PENDING:
            raise ChangeRequestClosedError
        return row

    def _record_decision(
        self,
        row: BookingChangeRequest,
        status: ChangeRequestStatus,
        decided_by: uuid.UUID,
        note: str | None,
    ) -> None:
        row.status = status
        row.decided_by = decided_by
        row.decided_at = self._now()
        row.decision_note = note

    async def approve_change(
        self, request_id: uuid.UUID, *, decided_by: uuid.UUID, note: str | None = None
    ) -> ChangeRequestRead:
        """Apply the change under all the normal booking rules.

        If they now fail (say the slot was taken meanwhile), the whole transaction
        rolls back: the booking is untouched and the request stays pending.
        """
        found = await self._repository.get_change_request(request_id)
        if found is None:
            raise NotFoundError("Change request not found.")
        # Lock booking first, then request: the same order as cancel_booking, so the
        # two can never deadlock each other.
        await self._load_for_change(found.booking_id)
        row = await self._lock_pending_request(request_id)
        self._record_decision(row, ChangeRequestStatus.APPROVED, decided_by, note)
        await self._session.flush()
        if row.kind is ChangeRequestKind.CANCEL:
            await self.cancel_booking(row.booking_id)
        else:
            assert row.new_start is not None  # noqa: S101  # guaranteed by a CHECK constraint
            await self.reschedule_booking(row.booking_id, BookingReschedule(start=row.new_start))
        return ChangeRequestRead.model_validate(row)

    async def reject_change(
        self, request_id: uuid.UUID, *, decided_by: uuid.UUID, note: str | None = None
    ) -> ChangeRequestRead:
        row = await self._lock_pending_request(request_id)
        self._record_decision(row, ChangeRequestStatus.REJECTED, decided_by, note)
        await self._session.flush()
        return ChangeRequestRead.model_validate(row)

    async def list_change_requests(
        self,
        *,
        status: ChangeRequestStatus | None = None,
        requested_by: uuid.UUID | None = None,
        limit: int = 200,
    ) -> list[ChangeRequestRead]:
        rows = await self._repository.list_change_requests(
            status=status, requested_by=requested_by, limit=limit
        )
        return [ChangeRequestRead.model_validate(row) for row in rows]

    async def with_bookings(self, requests: list[ChangeRequestRead]) -> list[ChangeRequestListItem]:
        rows = await self._repository.get_bookings(
            list(dict.fromkeys(request.booking_id for request in requests))
        )
        bookings = await self.with_customers([BookingRead.from_model(row) for row in rows])
        by_id = {booking.id: booking for booking in bookings}
        return [
            ChangeRequestListItem(**request.model_dump(), booking=by_id[request.booking_id])
            for request in requests
        ]

    # --- Slot holds: the agent reserves a time while the caller decides --------

    async def hold_slot(
        self,
        *,
        staff_id: uuid.UUID,
        service_id: uuid.UUID,
        start: datetime,
        call_id: uuid.UUID,
        customer_id: uuid.UUID | None = None,
        moving_booking_id: uuid.UUID | None = None,
    ) -> SlotHoldRead:
        """Reserve a time for this call. Holding it again simply renews the hold.

        A booking being moved doesn't count as in the way: 10:00 to 10:15 overlaps itself.
        """
        service = await self._catalog.get_bookable_service(service_id)
        await self._catalog.ensure_staff_offers(staff_id, service_id)
        slot_start = start.astimezone(UTC)
        slot_end = slot_start + timedelta(minutes=service.duration_minutes)
        await self._repository.lock_staff_calendar(staff_id)
        await self._repository.clear_replaceable_holds(staff_id, slot_start, slot_end, call_id)
        await self._ensure_bookable(staff_id, Interval(slot_start, slot_end))
        if await self._repository.has_confirmed_booking(
            staff_id, slot_start, slot_end, ignoring=moving_booking_id
        ):
            raise SlotTakenError
        hold = SlotHold(
            tenant_id=self._tenant_id,
            staff_id=staff_id,
            service_id=service_id,
            call_id=call_id,
            customer_id=customer_id,
            during=Range(slot_start, slot_end, bounds="[)"),
            # The database clock: every expiry check compares against it too.
            expires_at=func.now() + SLOT_HOLD_TTL,
        )
        await self._repository.add_hold(hold)
        return SlotHoldRead.from_model(hold)

    async def confirm_hold(
        self,
        hold_id: uuid.UUID,
        *,
        call_id: uuid.UUID,
        customer: CustomerInput,
        notes: str | None = None,
        idempotency_key: str | None = None,
        booked_for: str | None = None,
    ) -> BookingRead:
        """Turn this call's live hold into a booking, re-checking the rules at that moment.

        `booked_for` is who the appointment is for, when that isn't the customer: one phone
        can be a whole family's.
        """

        async def confirm() -> BookingRead:
            found = await self._repository.get_hold(hold_id)
            if found is None:
                raise HoldExpiredError
            # Calendar lock first, then the hold's row: the same order as hold_slot, so the
            # two can never deadlock each other.
            await self._repository.lock_staff_calendar(found.staff_id)
            hold = await self._repository.lock_live_hold(hold_id, call_id)
            if hold is None:
                raise HoldExpiredError
            during = hold.during
            held = SlotHoldRead.from_model(hold)
            await self._repository.delete_hold(hold)
            await self._ensure_bookable(held.staff_id, Interval(held.start, held.end))
            row = await self._customers.get_or_create(customer)
            booking = Booking(
                tenant_id=self._tenant_id,
                staff_id=held.staff_id,
                service_id=held.service_id,
                customer_id=row.id,
                call_id=call_id,
                during=during,
                source=BookingSource.AGENT,
                notes=notes,
                customer_name=booked_for or row.name,
            )
            await self._repository.add_booking(booking)
            created = BookingRead.from_model(booking)
            await self._messages.booking_changed(created, MessageKind.BOOKING_CONFIRMED)
            return created

        fingerprint = {
            "hold_id": str(hold_id),
            "call_id": str(call_id),
            "customer": customer.model_dump(mode="json"),
            "notes": notes,
            "booked_for": booked_for,
        }
        return await self._idempotent(_CONFIRM_HOLD_SCOPE, idempotency_key, fingerprint, confirm)

    async def release_hold(self, hold_id: uuid.UUID, *, call_id: uuid.UUID) -> bool:
        """Let go of a time the caller declined. Releasing one already gone is harmless."""
        return await self._repository.delete_call_holds(call_id, hold_id) > 0

    async def release_holds_for_call(self, call_id: uuid.UUID) -> int:
        return await self._repository.delete_call_holds(call_id)

    async def live_hold_for_call(self, call_id: uuid.UUID) -> SlotHoldRead | None:
        hold = await self._repository.live_hold_for_call(call_id)
        return SlotHoldRead.from_model(hold) if hold else None

    async def release_other_holds(self, call_id: uuid.UUID, *, keep_hold_id: uuid.UUID) -> None:
        await self._repository.delete_other_call_holds(call_id, keep_hold_id)

    async def upcoming_for_customer(
        self, customer_id: uuid.UUID, limit: int = 5
    ) -> list[BookingRead]:
        rows = await self._repository.upcoming_for_customer(customer_id, self._now(), limit)
        return [BookingRead.from_model(row) for row in rows]

    async def past_visits(self, customer_id: uuid.UUID) -> int:
        """Confirmed appointments this customer has already had here. 0 means a new patient."""
        return await self._repository.count_visits(customer_id, self._now())
