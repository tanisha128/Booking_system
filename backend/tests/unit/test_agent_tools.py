from datetime import UTC, datetime, timedelta

from receptionist.modules.agent.tools import _spread_out

NINE = datetime(2030, 1, 7, 9, 0, tzinfo=UTC)


def _every(minutes: int, until_hour: int = 17) -> list[datetime]:
    """Each start from 09:00 up to the given hour."""
    count = (until_hour - 9) * 60 // minutes
    return [NINE + timedelta(minutes=minutes * index) for index in range(count)]


def test_a_full_day_lists_every_half_hour_right_through_the_afternoon() -> None:
    offered = _spread_out(_every(30))

    assert offered == _every(30)
    assert len(offered) == 16


def test_fifteen_minute_starts_are_thinned_to_the_half_hours() -> None:
    assert _spread_out(_every(15)) == _every(30)


def test_a_free_time_on_the_half_hour_is_never_hidden_by_an_earlier_gap() -> None:
    """With 09:00 gone, counting 30 minutes from 09:15 used to hide every later o'clock time."""
    without_nine = [moment for moment in _every(15) if moment != NINE]

    offered = _spread_out(without_nine)

    assert set(_every(30)) - {NINE} <= set(offered)


def test_a_half_hour_with_only_a_later_start_still_offers_it() -> None:
    quarter_past_ten = NINE + timedelta(minutes=75)

    assert _spread_out([NINE, quarter_past_ten]) == [NINE, quarter_past_ten]


def test_the_list_is_in_order_without_repeats() -> None:
    times = [NINE + timedelta(hours=3), NINE, NINE + timedelta(hours=1), NINE]

    assert _spread_out(times) == sorted(set(times))


def test_no_free_times_offers_nothing() -> None:
    assert _spread_out([]) == []
