import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from receptionist.modules.calls.models import (
    Call,
    CallChannel,
    CallEvent,
    CallEventType,
    Handoff,
    HandoffReason,
    HandoffStatus,
)

_CALLS_IN_WINDOW = "c.started_at >= :start AND c.started_at < :end"
# A booking the agent made, not a repeat of one it already made, a move or a cancellation.
_NEW_BOOKING = (
    "e.type = 'tool_result' AND e.payload->>'tool' = 'confirm_booking' "
    "AND e.payload->'result'->>'ok' = 'true' "
    "AND NOT (e.payload->'result' ?| array['moved', 'cancelled', 'already_booked', "
    "'already_cancelled'])"
)
_OUTCOMES = text(
    f"""
    SELECT c.id,
        count(e.seq) FILTER (WHERE {_NEW_BOOKING}) AS booked,
        count(e.seq) FILTER (WHERE e.type = 'tool_result'
                             AND e.payload->'result'->>'moved' = 'true') AS moved,
        count(e.seq) FILTER (WHERE e.type = 'tool_result'
                             AND e.payload->'result'->>'cancelled' = 'true') AS cancelled,
        EXISTS (SELECT 1 FROM handoffs h
                WHERE h.tenant_id = c.tenant_id AND h.call_id = c.id) AS handed_off
    FROM calls c
    LEFT JOIN call_events e ON e.tenant_id = c.tenant_id AND e.call_id = c.id
        AND e.type = 'tool_result'
    WHERE c.id = ANY(:ids)
    GROUP BY c.id, c.tenant_id
    """  # noqa: S608 - joins constants; values are bound parameters
)
_ACTIVITY_TOTALS = text(
    f"""
    WITH window_calls AS (
        SELECT c.id, c.tenant_id, c.status, c.started_at, c.ended_at,
               EXISTS (SELECT 1 FROM handoffs h
                       WHERE h.tenant_id = c.tenant_id AND h.call_id = c.id) AS handed_off
        FROM calls c WHERE {_CALLS_IN_WINDOW}
    ),
    window_events AS (
        SELECT e.* FROM call_events e
        JOIN window_calls c ON c.tenant_id = e.tenant_id AND c.id = e.call_id
    )
    SELECT
        (SELECT count(*) FROM window_calls) AS calls,
        (SELECT count(*) FROM window_calls WHERE status = 'completed') AS completed_calls,
        (SELECT avg(extract(epoch FROM ended_at - started_at)) FROM window_calls
         WHERE ended_at IS NOT NULL) AS average_call_seconds,
        (SELECT count(*) FROM window_calls WHERE handed_off) AS handed_off_calls,
        count(*) FILTER (WHERE {_NEW_BOOKING}) AS booked,
        count(*) FILTER (WHERE e.type = 'tool_result'
                         AND e.payload->'result'->>'moved' = 'true') AS moved,
        count(*) FILTER (WHERE e.type = 'tool_result'
                         AND e.payload->'result'->>'cancelled' = 'true') AS cancelled,
        count(*) FILTER (WHERE e.type = 'barge_in') AS interruptions,
        count(*) FILTER (WHERE e.type = 'voice_turn' AND e.latency_ms IS NOT NULL)
            AS voice_turns,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY e.latency_ms)
            FILTER (WHERE e.type = 'voice_turn') AS voice_median_ms,
        percentile_cont(0.95) WITHIN GROUP (ORDER BY e.latency_ms)
            FILTER (WHERE e.type = 'voice_turn') AS voice_p95_ms,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY (e.payload->>'stt_ms')::float8)
            FILTER (WHERE e.type = 'voice_turn') AS speech_to_text_median_ms,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY (e.payload->>'agent_ms')::float8)
            FILTER (WHERE e.type = 'voice_turn') AS agent_median_ms,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY (e.payload->>'tts_first_audio_ms')::float8)
            FILTER (WHERE e.type = 'voice_turn') AS first_audio_median_ms,
        count(*) FILTER (WHERE e.type = 'tool_result' AND e.latency_ms IS NOT NULL)
            AS tool_calls,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY e.latency_ms)
            FILTER (WHERE e.type = 'tool_result') AS tool_median_ms,
        percentile_cont(0.95) WITHIN GROUP (ORDER BY e.latency_ms)
            FILTER (WHERE e.type = 'tool_result') AS tool_p95_ms
    FROM window_events e
    """  # noqa: S608 - joins constants; values are bound parameters
)
_ACTIVITY_HANDOFFS = text(
    f"""
    SELECT h.reason, count(*) FROM handoffs h
    JOIN calls c ON c.tenant_id = h.tenant_id AND c.id = h.call_id
    WHERE {_CALLS_IN_WINDOW}
    GROUP BY h.reason
    """  # noqa: S608 - joins constants; values are bound parameters
)
_ACTIVITY_BY_DAY = text(
    f"""
    SELECT (c.started_at AT TIME ZONE :zone)::date AS day,
           count(*) AS calls,
           count(*) FILTER (WHERE EXISTS (
               SELECT 1 FROM handoffs h WHERE h.tenant_id = c.tenant_id AND h.call_id = c.id
           )) AS handed_off,
           coalesce(sum((
               SELECT count(*) FROM call_events e
               WHERE e.tenant_id = c.tenant_id AND e.call_id = c.id AND {_NEW_BOOKING}
           )), 0) AS booked
    FROM calls c WHERE {_CALLS_IN_WINDOW}
    GROUP BY 1 ORDER BY 1
    """  # noqa: S608 - joins constants; values are bound parameters
)
_ACTIVITY_BY_HOUR = text(
    f"""
    SELECT extract(hour FROM c.started_at AT TIME ZONE :zone)::int AS hour, count(*) AS calls
    FROM calls c WHERE {_CALLS_IN_WINDOW}
    GROUP BY 1 ORDER BY 1
    """  # noqa: S608 - joins constants; values are bound parameters
)
_ACTIVITY_BOOKINGS = text(
    f"""
    SELECT e.payload->'result'->>'service' AS service,
           e.payload->'result'->>'staff' AS staff,
           count(*) AS booked
    FROM call_events e
    JOIN calls c ON c.tenant_id = e.tenant_id AND c.id = e.call_id
    WHERE {_CALLS_IN_WINDOW} AND {_NEW_BOOKING}
    GROUP BY 1, 2
    """  # noqa: S608 - joins constants; values are bound parameters
)


class CallRepository:
    """All queries run under RLS, so they only ever see the current tenant's rows."""

    def __init__(self, session: AsyncSession, tenant_id: uuid.UUID) -> None:
        self._session = session
        self._tenant_id = tenant_id

    # --- Calls ----------------------------------------------------------------

    async def insert_call(
        self,
        *,
        channel: CallChannel,
        caller_phone: str | None,
        customer_id: uuid.UUID | None,
        phone_number_id: uuid.UUID | None,
        provider_call_id: str | None,
    ) -> Call | None:
        """Insert a call. Returns None if this provider call id was already recorded."""
        call: Call | None = await self._session.scalar(
            insert(Call)
            .values(
                tenant_id=self._tenant_id,
                channel=channel,
                caller_phone=caller_phone,
                customer_id=customer_id,
                phone_number_id=phone_number_id,
                provider_call_id=provider_call_id,
            )
            .on_conflict_do_nothing(index_elements=[Call.tenant_id, Call.provider_call_id])
            .returning(Call)
        )
        return call

    async def get_call(self, call_id: uuid.UUID) -> Call | None:
        call: Call | None = await self._session.scalar(select(Call).where(Call.id == call_id))
        return call

    async def get_call_by_provider_id(self, provider_call_id: str) -> Call | None:
        call: Call | None = await self._session.scalar(
            select(Call).where(Call.provider_call_id == provider_call_id)
        )
        return call

    async def lock_call(self, call_id: uuid.UUID) -> Call | None:
        call: Call | None = await self._session.scalar(
            select(Call)
            .where(Call.id == call_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return call

    async def save(self, row: Call | Handoff) -> None:
        """Write changes, then reload values the database computes (timestamps)."""
        await self._session.flush()
        await self._session.refresh(row)

    async def list_calls(self, start: datetime, end: datetime, limit: int) -> Sequence[Call]:
        statement = (
            select(Call)
            .where(Call.started_at >= start, Call.started_at < end)
            .order_by(Call.started_at.desc(), Call.id)
            .limit(limit)
        )
        return (await self._session.scalars(statement)).all()

    async def outcomes(self, call_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
        """What each call did: bookings made, moved and cancelled, and whether staff took over."""
        if not call_ids:
            return {}
        rows = await self._session.execute(_OUTCOMES, {"ids": list(call_ids)})
        return {row["id"]: dict(row) for row in rows.mappings()}

    # --- Activity, for the dashboard ------------------------------------------
    # Calls are found by started_at, which is indexed; their events and handoffs by call.

    async def activity_totals(self, start: datetime, end: datetime) -> dict[str, Any]:
        row = await self._session.execute(_ACTIVITY_TOTALS, {"start": start, "end": end})
        return dict(row.mappings().one())

    async def activity_handoffs(self, start: datetime, end: datetime) -> dict[str, int]:
        rows = await self._session.execute(_ACTIVITY_HANDOFFS, {"start": start, "end": end})
        return {str(reason): int(count) for reason, count in rows.all()}

    async def activity_by_day(
        self, start: datetime, end: datetime, zone: str
    ) -> list[dict[str, Any]]:
        rows = await self._session.execute(
            _ACTIVITY_BY_DAY, {"start": start, "end": end, "zone": zone}
        )
        return [dict(row) for row in rows.mappings().all()]

    async def activity_by_hour(
        self, start: datetime, end: datetime, zone: str
    ) -> list[dict[str, Any]]:
        rows = await self._session.execute(
            _ACTIVITY_BY_HOUR, {"start": start, "end": end, "zone": zone}
        )
        return [dict(row) for row in rows.mappings().all()]

    async def activity_bookings(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        rows = await self._session.execute(_ACTIVITY_BOOKINGS, {"start": start, "end": end})
        return [dict(row) for row in rows.mappings().all()]

    async def add_past_call(
        self, call: Call, events: Sequence[CallEvent], handoff: Handoff | None
    ) -> None:
        self._session.add(call)
        await self._session.flush()
        self._session.add_all(events)
        if handoff is not None:
            self._session.add(handoff)
        await self._session.flush()

    # --- Events ---------------------------------------------------------------

    async def next_event_seq(self, call_id: uuid.UUID) -> int | None:
        """Atomically take the next position in the call. None if the call does not exist.

        A counter, not max(seq) + 1: simultaneous writers queue on the call's row
        rather than colliding. The row stays locked until the transaction ends, so
        keep event-writing transactions short.
        """
        taken: int | None = await self._session.scalar(
            update(Call)
            .where(Call.id == call_id)
            .values(next_event_seq=Call.next_event_seq + 1)
            .returning(Call.next_event_seq)
        )
        return None if taken is None else taken - 1

    async def add_event(
        self,
        call_id: uuid.UUID,
        seq: int,
        event_type: CallEventType,
        payload: dict[str, Any],
        latency_ms: int | None,
    ) -> CallEvent:
        event = CallEvent(
            tenant_id=self._tenant_id,
            call_id=call_id,
            seq=seq,
            type=event_type,
            payload=payload,
            latency_ms=latency_ms,
        )
        self._session.add(event)
        await self._session.flush()
        return event

    async def list_events(self, call_id: uuid.UUID) -> Sequence[CallEvent]:
        statement = select(CallEvent).where(CallEvent.call_id == call_id).order_by(CallEvent.seq)
        return (await self._session.scalars(statement)).all()

    # --- Handoffs -------------------------------------------------------------

    async def insert_handoff(
        self, call_id: uuid.UUID, reason: HandoffReason, notes: str | None
    ) -> Handoff | None:
        """Open a handoff. Returns None if this call already has an open one."""
        handoff: Handoff | None = await self._session.scalar(
            insert(Handoff)
            .values(tenant_id=self._tenant_id, call_id=call_id, reason=reason, notes=notes)
            .on_conflict_do_nothing(
                index_elements=[Handoff.tenant_id, Handoff.call_id],
                index_where=text("status <> 'resolved'"),
            )
            .returning(Handoff)
        )
        return handoff

    async def get_open_handoff(self, call_id: uuid.UUID) -> Handoff | None:
        handoff: Handoff | None = await self._session.scalar(
            select(Handoff).where(
                Handoff.call_id == call_id, Handoff.status != HandoffStatus.RESOLVED
            )
        )
        return handoff

    async def lock_handoff(self, handoff_id: uuid.UUID) -> Handoff | None:
        handoff: Handoff | None = await self._session.scalar(
            select(Handoff).where(Handoff.id == handoff_id).with_for_update()
        )
        return handoff

    async def list_handoffs(self, status: HandoffStatus | None, limit: int) -> Sequence[Handoff]:
        statement = select(Handoff).order_by(Handoff.created_at, Handoff.id).limit(limit)
        if status is not None:
            statement = statement.where(Handoff.status == status)
        return (await self._session.scalars(statement)).all()
