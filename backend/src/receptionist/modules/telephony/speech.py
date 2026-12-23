"""Reply text is written for reading. This makes it sound right when spoken.

The model is told to speak naturally, but a caller shouldn't hear "two zero three zero dash"
when it forgets, so this is enforced here too. It only changes how a reply sounds.
"""

import re
from datetime import datetime

# Unusual hyphens, spaces and quotes that models like and voices stumble over.
_LOOKALIKES = str.maketrans(
    {
        0x2010: "-",
        0x2011: "-",
        0x2012: "-",
        0x2013: "-",
        0x2014: ", ",
        0x00A0: " ",
        0x202F: " ",
        0x2019: "'",
    }
)
_FORMATTING = re.compile(r"[*_`#]")
_BOOKING_ID_SENTENCE = re.compile(
    r"\s*\b(?:your\s+|the\s+)?booking\s+(?:id|ref(?:erence)?|number)\b[^.!?]*[0-9a-f]{8}\b[.!?]?",
    re.IGNORECASE,
)
_BARE_REFERENCE = re.compile(r"\s*\[?\b[0-9a-f]{8}\b\]?")
_DATE_TIME = re.compile(r"\b(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})\b")
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_CLOCK_WITH_PERIOD = re.compile(r"\b(\d{1,2}):00\s*([AaPp])\.?[Mm]\.?")
_CLOCK = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b(?!\s*[AaPp]\.?[Mm])")


def _say_date(text: str) -> str:
    try:
        return datetime.strptime(text, "%Y-%m-%d").strftime("%A %d %B").replace(" 0", " ")
    except ValueError:
        return text


def _say_clock(match: re.Match[str]) -> str:
    hour, minute = int(match[1]), int(match[2])
    period = "AM" if hour < 12 else "PM"
    shown = hour % 12 or 12
    return f"{shown} {period}" if minute == 0 else f"{shown}:{minute:02d} {period}"


def spoken_text(text: str) -> str:
    cleaned = text.translate(_LOOKALIKES)
    cleaned = _FORMATTING.sub("", cleaned)
    cleaned = _BOOKING_ID_SENTENCE.sub("", cleaned)
    cleaned = _DATE_TIME.sub(lambda m: f"{_say_date(m[1])} at {m[2]}", cleaned)
    cleaned = _DATE.sub(lambda m: _say_date(m[0]), cleaned)
    cleaned = _CLOCK_WITH_PERIOD.sub(lambda m: f"{int(m[1])} {m[2].upper()}M", cleaned)
    cleaned = _CLOCK.sub(_say_clock, cleaned)
    cleaned = _BARE_REFERENCE.sub("", cleaned)
    return " ".join(cleaned.split()).strip()
