from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from receptionist.modules.scheduling.slots import Interval, free_slot_starts, shift_on_day

NEW_YORK = ZoneInfo("America/New_York")
KOLKATA = ZoneInfo("Asia/Kolkata")
DAY = date(2030, 1, 7)
LONG_AGO = datetime(2000, 1, 1, tzinfo=UTC)
THIRTY = timedelta(minutes=30)


def _at(hour: int, minute: int = 0) -> datetime:
    return datetime(2030, 1, 7, hour, minute, tzinfo=UTC)


def _starts(
    shift: Interval, busy: list[Interval] | None = None, not_before: datetime = LONG_AGO
) -> list[datetime]:
    return list(free_slot_starts([shift], busy or [], THIRTY, not_before))


def test_shift_is_converted_from_tenant_time_to_utc() -> None:
    shift = shift_on_day(DAY, time(9), time(17), KOLKATA)

    assert shift.start == datetime(2030, 1, 7, 3, 30, tzinfo=UTC)
    assert shift.end == datetime(2030, 1, 7, 11, 30, tzinfo=UTC)


def test_shift_follows_daylight_saving_changes() -> None:
    before = shift_on_day(date(2030, 3, 9), time(9), time(17), NEW_YORK)  # Saturday, UTC-5
    after = shift_on_day(date(2030, 3, 10), time(9), time(17), NEW_YORK)  # Sunday, UTC-4

    assert before.start == datetime(2030, 3, 9, 14, tzinfo=UTC)
    assert after.start == datetime(2030, 3, 10, 13, tzinfo=UTC)


def test_shift_spanning_the_clock_change_has_its_real_length() -> None:
    """On the spring-forward day, 01:00-05:00 local is only three hours long."""
    shift = shift_on_day(date(2030, 3, 10), time(1), time(5), NEW_YORK)

    assert shift.end - shift.start == timedelta(hours=3)
    assert len(_starts(shift)) == 11  # every 15 minutes, the last ending at the shift end


def test_slots_step_through_the_shift_and_fit_inside_it() -> None:
    assert _starts(Interval(_at(9), _at(10))) == [_at(9), _at(9, 15), _at(9, 30)]


def test_service_longer_than_the_shift_has_no_slots() -> None:
    assert _starts(Interval(_at(9), _at(9, 15))) == []


def test_busy_time_blocks_any_overlapping_slot() -> None:
    starts = _starts(Interval(_at(9), _at(11)), [Interval(_at(10), _at(10, 15))])

    assert starts == [_at(9), _at(9, 15), _at(9, 30), _at(10, 15), _at(10, 30)]


def test_slot_may_touch_busy_time_without_overlapping() -> None:
    assert _starts(Interval(_at(9), _at(10)), [Interval(_at(9, 30), _at(10))]) == [_at(9)]


def test_slots_in_the_past_are_hidden() -> None:
    assert _starts(Interval(_at(9), _at(10)), not_before=_at(9, 20)) == [_at(9, 30)]


def test_split_shifts_are_returned_in_order() -> None:
    afternoon = Interval(_at(14), _at(14, 30))
    morning = Interval(_at(9), _at(9, 30))

    assert list(free_slot_starts([afternoon, morning], [], THIRTY, LONG_AGO)) == [_at(9), _at(14)]
