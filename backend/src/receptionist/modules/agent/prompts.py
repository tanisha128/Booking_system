"""The system prompt. Every extra word costs seconds per call on a CPU, so it stays short.

It holds only what the model cannot get from a tool. Rules that must always hold are
enforced in code (policies.py, tools.py); the prompt just helps the model do well.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from receptionist.modules.agent.tools import booking_ref
from receptionist.modules.catalog.schemas import ServiceRead, StaffRead
from receptionist.modules.scheduling.schemas import BookingRead

_DAYS_LISTED = 8

_RULES = """Rules:
- Reply in one or two short sentences. Use only times and names you got from a tool.
- This is a phone call. Always say the date with the day, like "Friday the 11th", and times like \
"2 PM". Never read out booking ids.
- To book, go step by step, skipping what the caller has already said:
  1. Ask which service, and say which services we offer.
  2. If more than one of our staff offers it, name them and ask which one they want. Never \
choose for them.
  3. Ask which day, without listing dates. Never choose a day for them, not even today. If \
they don't know, check the next few days and suggest the first two with free times.
  4. Ask what time suits them. Don't suggest times before asking.
  5. Use check_availability. If their time is booked, say so. If another doctor is free then, \
ask if they want that doctor instead. Also tell them the remaining free times that day and ask \
which suits them. If they only said "morning" or "afternoon", offer two or three times in it.
  6. When they choose a time, call hold_slot, say the day, time and who it is with. If their \
name is unknown, ask what name to book it under; when they tell you, that is their yes. If you \
know it, ask them to confirm. Then call confirm_booking with their name.
- If they ask when someone is free, tell them the free times.
- If they say no to a time, ask what time suits them instead.
- A time like "12" or "3" means during opening hours. Never ask AM or PM.
- To move or cancel: call reschedule or cancel_booking with the booking id above, ask the \
caller to confirm, then call confirm_booking only after they say yes. Never use hold_slot to move \
a booking.
- If a tool returns an error, follow its message. Tell the caller only what is true.
- Never give medical advice. You can book the caller an appointment instead."""


def build_system_prompt(
    *,
    clinic_name: str,
    now: datetime,
    timezone: ZoneInfo,
    services: Sequence[ServiceRead],
    staff: Sequence[StaffRead],
    bookings: Sequence[BookingRead],
    caller_name: str | None,
    caller_visits: int,
) -> str:
    # On the hour: the model server only skips re-reading a prompt whose start hasn't changed,
    # so showing minutes made every turn of a live call slower. Booking rules use the real time.
    today = now.astimezone(timezone).replace(minute=0, second=0, microsecond=0)
    service_names = {service.id: service.name for service in services}
    staff_names = {member.id: member.display_name for member in staff}
    # Small models get relative dates wrong, so spell out what "Friday" means.
    calendar = ", ".join(
        (today + timedelta(days=offset)).strftime("%a %Y-%m-%d") for offset in range(_DAYS_LISTED)
    )
    catalog = "; ".join(
        f"{service.name} ({service.duration_minutes} min)"
        for service in services
        if service.is_active
    )
    team = "; ".join(
        f"{member.display_name} ({', '.join(_offered(member, service_names))})"
        for member in staff
        if member.is_active
    )
    booked = "; ".join(
        f"[{booking_ref(booking.id)}] {service_names.get(booking.service_id, 'Appointment')} with "
        f"{staff_names.get(booking.staff_id, 'staff')}, "
        f"{booking.start.astimezone(timezone).strftime('%a %Y-%m-%d %H:%M')}"
        f"{_for_someone_else(booking, caller_name)}"
        for booking in bookings
    )
    return (
        f"You are the phone receptionist for {clinic_name}.\n"
        f"Now: {today.strftime('%a %Y-%m-%d %H:%M')}. Next days: {calendar}.\n"
        f"Services: {catalog}.\n"
        f"Staff: {team}.\n"
        f"Caller: {caller_name or 'name unknown'}, {_visits(caller_visits)}. "
        f"Their bookings: {booked or 'none'}.\n"
        f"{_RULES}"
    )


def _for_someone_else(booking: BookingRead, caller_name: str | None) -> str:
    """So "cancel Ravi's appointment" finds the right one when a family shares a phone."""
    name = booking.customer_name
    return f", for {name}" if name and name != caller_name else ""


def _visits(count: int) -> str:
    if count == 0:
        return "new patient"
    return f"returning patient, {count} past visit{'s' if count > 1 else ''}"


def _offered(member: StaffRead, service_names: dict[uuid.UUID, str]) -> list[str]:
    return [service_names[key] for key in member.service_ids if key in service_names]
