import re
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from receptionist.core.db import E164_PATTERN
from receptionist.core.errors import (
    HandoffAlreadyClaimedError,
    HandoffClosedError,
    InvalidRequestError,
    NotFoundError,
)
from receptionist.modules.calls.models import (
    Call,
    CallChannel,
    CallEvent,
    CallEventType,
    CallStatus,
    Handoff,
    HandoffReason,
    HandoffStatus,
)
from receptionist.modules.calls.repository import CallRepository
from receptionist.modules.calls.schemas import (
    ActivityBooking,
    ActivityDay,
    ActivityHour,
    CallActivity,
    CallEventRead,
    CallListItem,
    CallRead,
    HandoffRead,
    PastCall,
)
from receptionist.modules.customers.schemas import CustomerInput
from receptionist.modules.customers.service import CustomerService
from receptionist.modules.scheduling.service import SchedulingService

MAX_LISTING_WINDOW = timedelta(days=62)

_E164 = re.compile(E164_PATTERN)


def _whole(value: object) -> int | None:
    """Counts come back as ints and medians as floats. Milliseconds are shown whole."""
    return None if value is None else round(float(value))  # type: ignore[arg-type]


class CallService:
    """Calls and their replayable event log.

    Events commit with the caller's transaction. To record something that must
    survive a failure (a tool call that was rejected, say), write the event in its
    own transaction, after the failed one has rolled back.
    """

    def __init__(self, session: AsyncSession, tenant_id: uuid.UUID) -> None:
        self._tenant_id = tenant_id
        self._repository = CallRepository(session, tenant_id)
        self._customers = CustomerService(session, tenant_id)
        self._scheduling = SchedulingService(session, tenant_id)

    async def _load(self, call_id: uuid.UUID) -> Call:
        call = await self._repository.get_call(call_id)
        if call is None:
            raise NotFoundError("Call not found.")
        return call

    async def start_call(
        self,
        *,
        channel: CallChannel,
        caller_phone: str | None = None,
        phone_number_id: uuid.UUID | None = None,
        provider_call_id: str | None = None,
    ) -> CallRead:
        """Open a call. A retried webhook returns the original call, with no second event."""
        if provider_call_id is not None:
            existing = await self._repository.get_call_by_provider_id(provider_call_id)
            if existing is not None:
                return CallRead.model_validate(existing)
        customer_id = None
        # Caller ID can be withheld or malformed; the call goes ahead either way.
        if caller_phone is not None and _E164.match(caller_phone):
            customer = await self._customers.get_or_create(CustomerInput(phone=caller_phone))
            customer_id = customer.id
        call = await self._repository.insert_call(
            channel=channel,
            caller_phone=caller_phone,
            customer_id=customer_id,
            phone_number_id=phone_number_id,
            provider_call_id=provider_call_id,
        )
        if call is None:  # lost a race with a simultaneous retry of the same webhook
            assert provider_call_id is not None  # noqa: S101  # only that id can conflict
            existing = await self._repository.get_call_by_provider_id(provider_call_id)
            assert existing is not None  # noqa: S101
            return CallRead.model_validate(existing)
        await self.record_event(call.id, CallEventType.CALL_STARTED, {"channel": channel.value})
        return CallRead.model_validate(call)

    async def end_call(
        self, call_id: uuid.UUID, status: CallStatus = CallStatus.COMPLETED
    ) -> CallRead:
        """Close a call and free its slot holds. Ending it twice changes nothing."""
        call = await self._repository.lock_call(call_id)
        if call is None:
            raise NotFoundError("Call not found.")
        if call.status is not CallStatus.IN_PROGRESS:
            return CallRead.model_validate(call)
        if status is CallStatus.IN_PROGRESS:
            raise InvalidRequestError("A call cannot end as in progress.")
        call.status = status
        # The database clock, like started_at: a CHECK requires ended_at >= started_at.
        call.ended_at = func.now()
        await self._repository.save(call)
        await self._scheduling.release_holds_for_call(call_id)
        await self.record_event(call_id, CallEventType.CALL_ENDED, {"status": status.value})
        return CallRead.model_validate(call)

    async def add_past_call(self, past: PastCall) -> uuid.UUID:
        """Load a call that already happened, with its events and handoff at their own times.

        For sample clinics: the live path stamps everything with the database clock instead.
        """
        call_id = uuid.uuid4()
        tenant_id = self._tenant_id
        call = Call(
            id=call_id,
            tenant_id=tenant_id,
            channel=CallChannel.WEBRTC,
            status=CallStatus.COMPLETED,
            caller_phone=past.caller_phone,
            customer_id=past.customer_id,
            started_at=past.started_at,
            ended_at=past.ended_at,
            next_event_seq=len(past.events),
        )
        events = [
            CallEvent(
                tenant_id=tenant_id,
                call_id=call_id,
                seq=seq,
                type=event.type,
                payload=event.payload,
                latency_ms=event.latency_ms,
                occurred_at=event.at,
            )
            for seq, event in enumerate(past.events)
        ]
        handoff = None
        if past.handoff is not None:
            handoff = Handoff(
                tenant_id=tenant_id,
                call_id=call_id,
                reason=past.handoff.reason,
                status=past.handoff.status,
                assigned_user_id=past.handoff.assigned_user_id,
                notes=past.handoff.notes,
                resolved_at=past.handoff.resolved_at,
                created_at=past.handoff.at,
                updated_at=past.handoff.resolved_at or past.handoff.at,
            )
        await self._repository.add_past_call(call, events, handoff)
        return call_id

    async def record_event(
        self,
        call_id: uuid.UUID,
        event_type: CallEventType,
        payload: dict[str, Any] | None = None,
        latency_ms: int | None = None,
    ) -> CallEventRead:
        seq = await self._repository.next_event_seq(call_id)
        if seq is None:
            raise NotFoundError("Call not found.")
        event = await self._repository.add_event(
            call_id, seq, event_type, payload or {}, latency_ms
        )
        return CallEventRead.model_validate(event)

    async def get_call(self, call_id: uuid.UUID) -> CallRead:
        return CallRead.model_validate(await self._load(call_id))

    async def list_calls(
        self, start: datetime, end: datetime, limit: int = 200
    ) -> list[CallListItem]:
        if end <= start:
            raise InvalidRequestError("end must be after start.")
        if end - start > MAX_LISTING_WINDOW:
            raise InvalidRequestError(f"The window cannot exceed {MAX_LISTING_WINDOW.days} days.")
        calls = await self._repository.list_calls(start, end, limit)
        outcomes = await self._repository.outcomes([call.id for call in calls])
        customers = await self._customers.get_many(
            list({call.customer_id for call in calls if call.customer_id is not None})
        )
        listed = []
        for call in calls:
            customer = customers.get(call.customer_id) if call.customer_id else None
            done = outcomes.get(call.id, {})
            listed.append(
                CallListItem(
                    **CallRead.model_validate(call).model_dump(),
                    caller_name=customer.name if customer is not None else None,
                    booked=done.get("booked", 0),
                    moved=done.get("moved", 0),
                    cancelled=done.get("cancelled", 0),
                    handed_off=done.get("handed_off", False),
                )
            )
        return listed

    async def activity(self, start: datetime, end: datetime, zone: str) -> CallActivity:
        """What happened on the calls started in [start, end). Days are in `zone`."""
        totals = await self._repository.activity_totals(start, end)
        whole = {name: _whole(value) for name, value in totals.items()}
        average = totals["average_call_seconds"]
        return CallActivity(
            **{name: value for name, value in whole.items() if name != "average_call_seconds"},
            average_call_seconds=None if average is None else round(float(average), 1),
            handoffs_by_reason=await self._repository.activity_handoffs(start, end),
            by_day=[
                ActivityDay(**day)
                for day in await self._repository.activity_by_day(start, end, zone)
            ],
            by_hour=[
                ActivityHour(**hour)
                for hour in await self._repository.activity_by_hour(start, end, zone)
            ],
            bookings=[
                ActivityBooking(**booking)
                for booking in await self._repository.activity_bookings(start, end)
            ],
        )

    async def list_events(self, call_id: uuid.UUID) -> list[CallEventRead]:
        """Everything that happened on the call, in order: enough to replay it."""
        await self._load(call_id)
        events = await self._repository.list_events(call_id)
        return [CallEventRead.model_validate(event) for event in events]


class HandoffService:
    def __init__(self, session: AsyncSession, tenant_id: uuid.UUID) -> None:
        self._repository = CallRepository(session, tenant_id)
        self._calls = CallService(session, tenant_id)

    async def create_handoff(
        self, call_id: uuid.UUID, reason: HandoffReason, notes: str | None = None
    ) -> HandoffRead:
        """Escalate a call. A retry returns the open handoff instead of starting another."""
        await self._calls.get_call(call_id)
        handoff = await self._repository.insert_handoff(call_id, reason, notes)
        if handoff is None:
            existing = await self._repository.get_open_handoff(call_id)
            assert existing is not None  # noqa: S101  # that is why the insert was skipped
            return HandoffRead.model_validate(existing)
        await self._calls.record_event(
            call_id,
            CallEventType.HANDOFF,
            {"handoff_id": str(handoff.id), "reason": reason.value},
        )
        return HandoffRead.model_validate(handoff)

    async def _lock(self, handoff_id: uuid.UUID) -> Handoff:
        handoff = await self._repository.lock_handoff(handoff_id)
        if handoff is None:
            raise NotFoundError("Handoff not found.")
        return handoff

    async def claim(self, handoff_id: uuid.UUID, user_id: uuid.UUID) -> HandoffRead:
        """Take a handoff from the queue. Claiming your own again is harmless."""
        handoff = await self._lock(handoff_id)
        if handoff.status is HandoffStatus.RESOLVED:
            raise HandoffClosedError
        if handoff.status is HandoffStatus.CLAIMED:
            if handoff.assigned_user_id != user_id:
                raise HandoffAlreadyClaimedError
            return HandoffRead.model_validate(handoff)
        handoff.status = HandoffStatus.CLAIMED
        handoff.assigned_user_id = user_id
        await self._repository.save(handoff)
        return HandoffRead.model_validate(handoff)

    async def resolve(
        self, handoff_id: uuid.UUID, user_id: uuid.UUID, notes: str | None = None
    ) -> HandoffRead:
        handoff = await self._lock(handoff_id)
        if handoff.status is HandoffStatus.RESOLVED:
            raise HandoffClosedError
        handoff.status = HandoffStatus.RESOLVED
        handoff.assigned_user_id = handoff.assigned_user_id or user_id
        handoff.resolved_at = func.now()
        if notes is not None:
            handoff.notes = notes
        await self._repository.save(handoff)
        return HandoffRead.model_validate(handoff)

    async def list_handoffs(
        self, status: HandoffStatus | None = None, limit: int = 200
    ) -> list[HandoffRead]:
        """The queue, oldest first."""
        handoffs = await self._repository.list_handoffs(status, limit)
        return [HandoffRead.model_validate(handoff) for handoff in handoffs]
