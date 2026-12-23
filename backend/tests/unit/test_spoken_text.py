import pytest

from receptionist.modules.telephony.speech import spoken_text


@pytest.mark.parametrize(
    ("written", "spoken"),
    [
        ("Your slot is at 10:00 AM tomorrow.", "Your slot is at 10 AM tomorrow."),
        ("Booked for 14:30.", "Booked for 2:30 PM."),
        ("Booked for 09:00.", "Booked for 9 AM."),
        ("Booked for 12:00.", "Booked for 12 PM."),
        ("Early, at 00:15.", "Early, at 12:15 AM."),
        ("It's on 2030-01-12.", "It's on Saturday 12 January."),
        ("It's at 2030-01-09T10:00.", "It's at Wednesday 9 January at 10 AM."),
        ("Done. Booking ID: 77f03477.", "Done."),
        ("Your booking id is 77f03477. See you then!", "See you then!"),
        ("Your booking [ab12cd34] is confirmed.", "Your booking is confirmed."),
        ("**All** done.", "All done."),
        ("A  lot   of    spaces.", "A lot of spaces."),
    ],
)
def test_replies_are_rewritten_to_sound_right(written: str, spoken: str) -> None:
    assert spoken_text(written) == spoken


def test_characters_the_model_likes_do_not_reach_the_voice() -> None:
    written = f"Tue{chr(0x202F)}2030{chr(0x2011)}01{chr(0x2011)}08{chr(0xA0)}at 09:00"

    assert spoken_text(written) == "Tue Tuesday 8 January at 9 AM"


def test_an_impossible_date_is_left_alone() -> None:
    assert spoken_text("On 2030-13-45.") == "On 2030-13-45."


@pytest.mark.parametrize(
    "plain",
    ["Hello, how can I help you today?", "Which doctor would you like?", "It's a 30 minute visit."],
)
def test_ordinary_sentences_are_untouched(plain: str) -> None:
    assert spoken_text(plain) == plain
