"""What the texts to patients say."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from receptionist.modules.messaging.models import MessageKind
from receptionist.modules.messaging.texts import BookingFacts, booking_text, clock, when

KOLKATA = ZoneInfo("Asia/Kolkata")
# Wednesday 23 December 2026, 4:30 PM in Kolkata.
START = datetime(2026, 12, 23, 11, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)


def _facts(customer: str | None = "Priya", booked_for: str | None = "Priya") -> BookingFacts:
    return BookingFacts(
        clinic="Sunrise Clinic",
        service="Consultation",
        staff="Dr. Mehta",
        start=START,
        timezone=KOLKATA,
        customer_name=customer,
        booked_for=booked_for,
    )


def test_times_read_the_way_people_write_them() -> None:
    assert clock(datetime(2026, 1, 1, 16, 30)) == "4:30 PM"
    assert clock(datetime(2026, 1, 1, 9, 0)) == "9 AM"
    assert clock(datetime(2026, 1, 1, 0, 15)) == "12:15 AM"
    assert clock(datetime(2026, 1, 1, 12, 0)) == "12 PM"
    assert when(START.astimezone(KOLKATA)) == "Wed 23 Dec at 4:30 PM"


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (
            MessageKind.BOOKING_CONFIRMED,
            "Hi Priya, your Consultation with Dr. Mehta at Sunrise Clinic is booked for "
            "Wed 23 Dec at 4:30 PM. To change it, just call us.",
        ),
        (
            MessageKind.BOOKING_MOVED,
            "Hi Priya, your Consultation with Dr. Mehta at Sunrise Clinic has moved to "
            "Wed 23 Dec at 4:30 PM.",
        ),
        (
            MessageKind.BOOKING_CANCELLED,
            "Hi Priya, your Consultation with Dr. Mehta at Sunrise Clinic on "
            "Wed 23 Dec at 4:30 PM has been cancelled.",
        ),
        (
            MessageKind.REMINDER,
            "Hi Priya, a reminder that your Consultation with Dr. Mehta at Sunrise Clinic is "
            "tomorrow at 4:30 PM. To change it, just call us.",
        ),
    ],
)
def test_each_kind_of_text(kind: MessageKind, expected: str) -> None:
    text = booking_text(kind, _facts(), NOW)

    assert text == expected
    assert len(text) <= 160  # one SMS


def test_a_booking_for_someone_else_names_them() -> None:
    text = booking_text(MessageKind.BOOKING_CONFIRMED, _facts("Priya", "Seema"), NOW)

    assert text.startswith("Hi Priya, Seema's Consultation with Dr. Mehta")


def test_placeholders_are_not_used_as_names() -> None:
    for name in ("Caller", "unknown", "Sunrise Clinic", "  "):
        text = booking_text(MessageKind.BOOKING_CONFIRMED, _facts(name, None), NOW)
        assert text.startswith("Hello, your Consultation")


def test_a_late_reminder_says_today() -> None:
    same_morning = datetime(2026, 12, 23, 3, 0, tzinfo=UTC)

    text = booking_text(MessageKind.REMINDER, _facts(), same_morning)

    assert "is today at 4:30 PM" in text
