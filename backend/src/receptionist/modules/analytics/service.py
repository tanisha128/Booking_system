"""The overview: how calls went. Built from the call log, which the calls module owns."""

import uuid
from datetime import date, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from receptionist.core.errors import InvalidRequestError
from receptionist.modules.analytics.schemas import (
    DayRead,
    LatencyRead,
    SummaryRead,
    VoiceLatencyRead,
)
from receptionist.modules.calls.schemas import CallActivity
from receptionist.modules.calls.service import CallService
from receptionist.modules.tenancy.service import TenancyService

MAX_SUMMARY_WINDOW = timedelta(days=92)


def _days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


class AnalyticsService:
    def __init__(self, session: AsyncSession, tenant_id: uuid.UUID) -> None:
        self._calls = CallService(session, tenant_id)
        self._tenancy = TenancyService(session, tenant_id)

    async def summary(self, start: datetime, end: datetime) -> SummaryRead:
        if end <= start:
            raise InvalidRequestError("end must be after start.")
        if end - start > MAX_SUMMARY_WINDOW:
            raise InvalidRequestError(f"The window cannot exceed {MAX_SUMMARY_WINDOW.days} days.")
        zone = await self._tenancy.timezone()
        activity = await self._calls.activity(start, end, str(zone))
        return SummaryRead(
            start=start,
            end=end,
            timezone=str(zone),
            calls=activity.calls,
            completed_calls=activity.completed_calls,
            average_call_seconds=activity.average_call_seconds,
            handed_off_calls=activity.handed_off_calls,
            handoff_rate=activity.handed_off_calls / activity.calls if activity.calls else None,
            handoffs_by_reason=activity.handoffs_by_reason,
            booked_by_agent=activity.booked,
            moved_by_agent=activity.moved,
            cancelled_by_agent=activity.cancelled,
            interruptions=activity.interruptions,
            voice_latency=VoiceLatencyRead(
                total=LatencyRead(
                    count=activity.voice_turns,
                    median_ms=activity.voice_median_ms,
                    p95_ms=activity.voice_p95_ms,
                ),
                speech_to_text_median_ms=activity.speech_to_text_median_ms,
                agent_median_ms=activity.agent_median_ms,
                first_audio_median_ms=activity.first_audio_median_ms,
            ),
            tool_latency=LatencyRead(
                count=activity.tool_calls,
                median_ms=activity.tool_median_ms,
                p95_ms=activity.tool_p95_ms,
            ),
            by_day=self._by_day(activity, start.astimezone(zone).date(), _last_day(end, zone)),
        )

    def _by_day(self, activity: CallActivity, first: date, last: date) -> list[DayRead]:
        """Every day in the window, including the quiet ones, so a chart has no gaps."""
        found = {day.day: DayRead(**day.model_dump()) for day in activity.by_day}
        return [
            found.get(day, DayRead(day=day, calls=0, handed_off=0, booked=0))
            for day in _days(first, last)
        ]


def _last_day(end: datetime, zone: object) -> date:
    """The window is closed-open, so an end at local midnight doesn't add an empty day."""
    return (end - timedelta(microseconds=1)).astimezone(zone).date()  # type: ignore[arg-type]
