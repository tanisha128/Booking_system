"""What each text says. Short enough for one SMS in most cases, and in the clinic's own time."""

from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from receptionist.modules.messaging.models import MessageKind

# Placeholders some callers' records hold instead of a name. Better no name than these.
_NOT_NAMES = {"caller", "unknown", "patient", "customer"}


@dataclass(frozen=True)
class BookingFacts:
    clinic: str
    service: str
    staff: str
    start: datetime
    timezone: ZoneInfo
    # Whose phone it is, and who the appointment is for: a parent often books for a child.
    customer_name: str | None
    booked_for: str | None


def clean_name(name: str | None, clinic: str) -> str | None:
    if name is None:
        return None
    name = " ".join(name.split())
    if not name or name.lower() in _NOT_NAMES or name.lower() == clinic.strip().lower():
        return None
    return name


def clock(moment: datetime) -> str:
    """4:30 PM, or 4 PM on the hour, as people write it."""
    hour = moment.hour % 12 or 12
    minutes = f":{moment.minute:02d}" if moment.minute else ""
    return f"{hour}{minutes} {'AM' if moment.hour < 12 else 'PM'}"


def when(moment: datetime) -> str:
    """Wed 23 Dec at 4:30 PM."""
    return f"{moment:%a} {moment.day} {moment:%b} at {clock(moment)}"


def _day_word(moment: datetime, today: date) -> str:
    days = (moment.date() - today).days
    if days == 0:
        return "today"
    if days == 1:
        return "tomorrow"
    return f"on {moment:%a} {moment.day} {moment:%b}"


def booking_text(kind: MessageKind, facts: BookingFacts, now: datetime) -> str:
    local = facts.start.astimezone(facts.timezone)
    owner = clean_name(facts.customer_name, facts.clinic)
    patient = clean_name(facts.booked_for, facts.clinic) or owner
    greeting = f"Hi {owner}" if owner else "Hello"
    if patient and owner and patient.lower() != owner.lower():
        whose = f"{patient}'s"
    else:
        whose = "your"
        greeting = f"Hi {patient}" if patient else "Hello"
    visit = f"{whose} {facts.service} with {facts.staff} at {facts.clinic}"

    if kind is MessageKind.BOOKING_CONFIRMED:
        return f"{greeting}, {visit} is booked for {when(local)}. To change it, just call us."
    if kind is MessageKind.BOOKING_MOVED:
        return f"{greeting}, {visit} has moved to {when(local)}."
    if kind is MessageKind.BOOKING_CANCELLED:
        return f"{greeting}, {visit} on {when(local)} has been cancelled."
    if kind is MessageKind.REMINDER:
        today = now.astimezone(facts.timezone).date()
        day = _day_word(local, today)
        return (
            f"{greeting}, a reminder that {visit} is {day} at {clock(local)}. "
            "To change it, just call us."
        )
    raise ValueError(f"{kind} is not about a booking")


def check_text(clinic: str) -> str:
    """The text of a test message, sent from the dashboard to check the phone works."""
    return (
        f"This is a test message from {clinic}'s AI receptionist. "
        "If you got it, texts to patients are working."
    )
