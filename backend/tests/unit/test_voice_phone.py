import pytest

from receptionist.modules.telephony.schemas import international_number


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("+91 98765 43210", "+919876543210"),
        ("+91-98765-43210", "+919876543210"),
        ("0091 9876543210", "+919876543210"),
        ("+1 (555) 010-0123", "+15550100123"),
        ("+919876543210", "+919876543210"),
    ],
)
def test_common_ways_of_writing_a_number_are_accepted(typed: str, stored: str) -> None:
    assert international_number(typed) == stored


@pytest.mark.parametrize(
    "typed",
    ["9876543210", "09876543210", "", None, "+0 123 456", "+91 98765 4321O", "call me"],
)
def test_a_number_that_cannot_book_is_refused(typed: str | None) -> None:
    """A 10-digit number without +91 is the one that went wrong in a real test."""
    assert international_number(typed) is None
