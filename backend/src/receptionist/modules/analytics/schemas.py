"""What the dashboard's overview shows."""

from datetime import date, datetime

from receptionist.core.schemas import ResponseModel


class LatencyRead(ResponseModel):
    count: int
    median_ms: int | None
    p95_ms: int | None


class VoiceLatencyRead(ResponseModel):
    """From the caller stopping to the reply starting, and the parts it's made of."""

    total: LatencyRead
    speech_to_text_median_ms: int | None
    agent_median_ms: int | None
    first_audio_median_ms: int | None


class DayRead(ResponseModel):
    day: date  # in the clinic's own time zone
    calls: int
    handed_off: int
    booked: int


class SummaryRead(ResponseModel):
    start: datetime
    end: datetime
    timezone: str
    calls: int
    completed_calls: int
    average_call_seconds: float | None
    handed_off_calls: int
    handoff_rate: float | None  # share of calls a person had to take over
    handoffs_by_reason: dict[str, int]
    booked_by_agent: int
    moved_by_agent: int
    cancelled_by_agent: int
    interruptions: int
    voice_latency: VoiceLatencyRead
    tool_latency: LatencyRead
    by_day: list[DayRead]
