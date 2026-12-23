from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from receptionist.modules.agent.prompts import build_system_prompt

KOLKATA = ZoneInfo("Asia/Kolkata")
TWO_PM_LOCAL = datetime(2030, 1, 7, 14, 0, tzinfo=KOLKATA).astimezone(UTC)


def _prompt(now: datetime) -> str:
    return build_system_prompt(
        clinic_name="Sunrise",
        now=now,
        timezone=KOLKATA,
        services=[],
        staff=[],
        bookings=[],
        caller_name=None,
        caller_visits=0,
    )


@pytest.mark.parametrize(
    ("name", "visits", "line"),
    [
        (None, 0, "Caller: name unknown, new patient."),
        ("Ravi", 1, "Caller: Ravi, returning patient, 1 past visit."),
        ("Ravi", 3, "Caller: Ravi, returning patient, 3 past visits."),
    ],
)
def test_the_prompt_says_whether_the_caller_has_been_in_before(
    name: str | None, visits: int, line: str
) -> None:
    prompt = build_system_prompt(
        clinic_name="Sunrise",
        now=TWO_PM_LOCAL,
        timezone=KOLKATA,
        services=[],
        staff=[],
        bookings=[],
        caller_name=name,
        caller_visits=visits,
    )

    assert line in prompt
    assert "ask what name to book it under" in prompt


def test_the_prompt_does_not_change_within_an_hour_of_a_call() -> None:
    assert _prompt(TWO_PM_LOCAL) == _prompt(TWO_PM_LOCAL + timedelta(minutes=59, seconds=59))


def test_the_prompt_shows_the_clinics_local_hour_and_moves_on_with_the_clock() -> None:
    assert "Now: Mon 2030-01-07 14:00." in _prompt(TWO_PM_LOCAL + timedelta(minutes=45))
    assert "Now: Mon 2030-01-07 15:00." in _prompt(TWO_PM_LOCAL + timedelta(hours=1))


def test_the_prompt_asks_for_replies_that_sound_right_on_the_phone() -> None:
    """Callers heard booking ids and dates like 2030-01-08 read out before this."""
    prompt = _prompt(TWO_PM_LOCAL)

    assert "phone call" in prompt
    assert "Never read out booking ids" in prompt
