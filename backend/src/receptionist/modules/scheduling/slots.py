"""Pure slot arithmetic: no database, no clock, so every rule is directly testable.

All computed instants are UTC. Python's arithmetic on two datetimes in the same
zone is wall-clock arithmetic and ignores daylight-saving changes, so shifts are
converted to UTC as soon as they are placed on a calendar day.
"""

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

SLOT_STEP = timedelta(minutes=15)


@dataclass(frozen=True, order=True)
class Interval:
    """A closed-open [start, end) span of time."""

    start: datetime
    end: datetime

    def overlaps(self, other: "Interval") -> bool:
        return self.start < other.end and other.start < self.end

    def contains(self, other: "Interval") -> bool:
        return self.start <= other.start and other.end <= self.end


def shift_on_day(day: date, start: time, end: time, timezone: ZoneInfo) -> Interval:
    """Place a weekly shift, given in tenant-local time, on a calendar day."""
    return Interval(
        datetime.combine(day, start, timezone).astimezone(UTC),
        datetime.combine(day, end, timezone).astimezone(UTC),
    )


def free_slot_starts(
    shifts: Iterable[Interval],
    busy: Sequence[Interval],
    duration: timedelta,
    not_before: datetime,
) -> Iterator[datetime]:
    """Yield each start, stepped from the shift start, where `duration` fits free of `busy`."""
    for shift in sorted(shifts):
        start = shift.start
        while start + duration <= shift.end:
            candidate = Interval(start, start + duration)
            if start >= not_before and not any(candidate.overlaps(block) for block in busy):
                yield start
            start += SLOT_STEP
