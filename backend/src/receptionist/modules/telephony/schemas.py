"""The first message on a voice connection."""

import re
from typing import Literal

from pydantic import Field

from receptionist.core.db import E164_PATTERN
from receptionist.core.schemas import RequestModel

_SEPARATORS = re.compile(r"[\s().-]")
_E164 = re.compile(E164_PATTERN)
NEEDS_COUNTRY_CODE = (
    "Enter the caller's phone number with its country code, for example +91 98765 43210."
)


def international_number(text: str | None) -> str | None:
    """+91 98765-43210 and 0091 9876543210 both become +919876543210. None if it can't be.

    Bookings belong to a phone number, so a number without its country code can't book. In a
    test, a 10-digit number without +91 led to a whole conversation ending in a refusal.
    """
    if not text:
        return None
    digits = _SEPARATORS.sub("", text)
    if digits.startswith("00"):
        digits = "+" + digits[2:]
    return digits if _E164.fullmatch(digits) else None


class VoiceStart(RequestModel):
    """The token is sent here, not in the URL, so it can't end up in a log."""

    type: Literal["start"]
    token: str = Field(min_length=1, max_length=4096)
    caller_phone: str | None = Field(default=None, max_length=32)
