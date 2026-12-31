"""The sample clinic a guest explores: made-up doctors, patients, appointments and calls.

Everything is placed relative to when the guest arrives, so the overview's last seven days
are never empty and the calendar has appointments this week and next. No one here is a real
person, and the dashboard says so on every page of a sample clinic.

It goes through the same services as the dashboard and the receptionist, so the sample obeys
every rule real data does: bookings only inside working hours, never two at once, none
during leave. Calls are the exception: they happened in the past, so they are loaded with
their own times instead of the database clock.
"""

import random
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from receptionist.core.errors import AppError
from receptionist.modules.agent.policies import spoken_day
from receptionist.modules.calls.models import CallEventType, HandoffReason, HandoffStatus
from receptionist.modules.calls.schemas import PastCall, PastEvent, PastHandoff
from receptionist.modules.calls.service import CallService
from receptionist.modules.catalog.schemas import ServiceCreate, StaffCreate
from receptionist.modules.catalog.service import CatalogService
from receptionist.modules.customers.schemas import CustomerInput
from receptionist.modules.customers.service import CustomerService
from receptionist.modules.scheduling.models import BookingSource
from receptionist.modules.scheduling.schemas import BookingCreate, Shift, TimeOffCreate
from receptionist.modules.scheduling.service import SchedulingService

SAMPLE_CLINIC_NAME = "Sample Family Clinic"
SAMPLE_TIMEZONE = "Asia/Kolkata"

# Minutes each service takes.
SERVICES = {
    "General consultation": 20,
    "Child checkup": 30,
    "Blood test": 15,
    "Physiotherapy": 45,
    "Dental cleaning": 30,
}

WEEKDAYS = (1, 2, 3, 4, 5)


@dataclass(frozen=True)
class _Doctor:
    name: str
    services: tuple[str, ...]
    shifts: tuple[tuple[tuple[int, ...], str, str], ...]  # (ISO weekdays, start, end)


DOCTORS = (
    _Doctor(
        "Dr. Asha Menon",
        ("General consultation", "Blood test"),
        ((WEEKDAYS, "09:00", "13:00"), (WEEKDAYS, "14:00", "18:00"), ((6,), "09:00", "13:00")),
    ),
    _Doctor(
        "Dr. Rohan Iyer",
        ("Child checkup", "General consultation"),
        ((WEEKDAYS, "10:00", "14:00"), (WEEKDAYS, "15:00", "19:00")),
    ),
    _Doctor(
        "Dr. Kavya Nair",
        ("Physiotherapy",),
        (((1, 3, 5), "10:00", "17:00"), ((6,), "10:00", "13:00")),
    ),
    _Doctor(
        "Dr. Sameer Joshi",
        ("Dental cleaning",),
        (((2, 3, 4, 5, 6), "10:00", "14:00"), ((2, 3, 4, 5, 6), "15:00", "19:00")),
    ),
)

# The doctor on leave, so a guest sees how leave shows and how the receptionist handles it.
ON_LEAVE = "Dr. Rohan Iyer"


def _next_working_days(today: date, doctor_name: str, count: int) -> tuple[date, date]:
    """The first and last of the doctor's next `count` working days, starting tomorrow."""
    doctor = next(d for d in DOCTORS if d.name == doctor_name)
    works = {day for days, _, _ in doctor.shifts for day in days}
    found: list[date] = []
    day = today
    while len(found) < count:
        day += timedelta(days=1)
        if day.isoweekday() in works:
            found.append(day)
    return found[0], found[-1]


PATIENTS = (
    ("Priya Sharma", "+919800000101"),
    ("Arjun Mehta", "+919800000102"),
    ("Neha Kulkarni", "+919800000103"),
    ("Vikram Rao", "+919800000104"),
    ("Ananya Das", "+919800000105"),
    ("Rahul Verma", "+919800000106"),
    ("Sneha Pillai", "+919800000107"),
    ("Karan Malhotra", "+919800000108"),
    ("Meera Joshi", "+919800000109"),
    ("Imran Khan", "+919800000110"),
    ("Pooja Reddy", "+919800000111"),
    ("Aditya Singh", "+919800000112"),
    ("Fatima Sheikh", "+919800000113"),
    ("Rohit Gupta", "+919800000114"),
    ("Lakshmi Narayan", "+919800000115"),
    ("Siddharth Bose", "+919800000116"),
)

# How many calls came in each day, from 13 days ago to today: busier lately.
CALLS_PER_DAY = (2, 3, 2, 3, 1, 2, 2, 3, 4, 3, 5, 4, 4, 3)

# The hours callers ring at, weighted towards late morning.
CALL_HOURS = (9, 10, 10, 10, 11, 11, 11, 11, 12, 12, 13, 14, 15, 15, 16, 16, 17, 17, 18, 19)

# Days, from today, that the front desk has booked visits into.
FRONT_DESK_DAYS = 7

HANDOFFS = (
    (
        HandoffReason.MEDICAL,
        "My son has had a fever for three days. Should I bring him in today?",
        "I can't give medical advice, so I'm passing you to a member of our team now.",
    ),
    (
        HandoffReason.CALLER_REQUEST,
        "Can I please speak to someone at the front desk?",
        "Of course. I'm passing you to a member of our team.",
    ),
    (
        HandoffReason.URGENT,
        "I've had bad chest pain since this morning.",
        "If this is an emergency, please call 112 right away. "
        "I'm passing you to a member of our team now.",
    ),
    (
        HandoffReason.LOW_CONFIDENCE,
        "It's about that form from last time, the one for my insurance.",
        "I'm sorry, I'm not sure I can help with that. I'm passing you to a member of our team.",
    ),
)

QUESTIONS = (
    ("What time do you close on Saturday?", "On Saturdays we're open from 9 AM to 1 PM."),
    (
        "Do I need to fast before a blood test?",
        "Our team will tell you when you book. Would you like me to book a blood test for you?",
    ),
    ("Is there parking near the clinic?", "Yes, there's free parking right outside."),
)


def spoken_time(moment: datetime) -> str:
    """ "11 AM", "2:30 PM"."""
    hour = moment.hour % 12 or 12
    minutes = "" if moment.minute == 0 else f":{moment.minute:02d}"
    return f"{hour}{minutes} {'AM' if moment.hour < 12 else 'PM'}"


def spoken_when(moment: datetime) -> str:
    return f"{spoken_day(moment.date())} at {spoken_time(moment)}"


def _article(service: str) -> str:
    return f"an {service.lower()}" if service[0] in "AEIOU" else f"a {service.lower()}"


class _Turns:
    """Builds one call's events, a few seconds apart, as a real call would log them."""

    def __init__(self, started: datetime, rng: random.Random) -> None:
        self.at = started
        self.rng = rng
        self.events: list[PastEvent] = [PastEvent(CallEventType.CALL_STARTED, started)]

    def _tick(self, low: float, high: float) -> datetime:
        self.at += timedelta(seconds=self.rng.uniform(low, high))
        return self.at

    def agent(self, text: str, *, replying: bool = True) -> None:
        self.events.append(PastEvent(CallEventType.AGENT_TURN, self._tick(1, 2), {"text": text}))
        if replying:
            stt = self.rng.randint(250, 520)
            agent = self.rng.randint(650, 1500)
            audio = self.rng.randint(60, 180)
            total = 600 + stt + agent + audio
            metrics = {
                "end_silence_ms": 600,
                "stt_ms": stt,
                "agent_ms": agent,
                "tts_first_audio_ms": audio,
                "total_ms": total,
                "spoken": True,
                "interrupted": False,
            }
            self.events.append(PastEvent(CallEventType.VOICE_TURN, self.at, metrics, total))

    def caller(self, text: str) -> None:
        self.events.append(PastEvent(CallEventType.CALLER_TURN, self._tick(3, 8), {"text": text}))

    def tool(self, name: str, args: dict[str, Any], result: dict[str, Any]) -> None:
        thinking = self.rng.randint(500, 1300)
        self.events.append(
            PastEvent(
                CallEventType.TOOL_CALL,
                self._tick(0.5, 1.5),
                {"tool": name, "args": args},
                thinking,
            )
        )
        took = self.rng.randint(15, 90)
        self.events.append(
            PastEvent(
                CallEventType.TOOL_RESULT,
                self._tick(0.05, 0.2),
                {"tool": name, "result": {"ok": True, **result}},
                took,
            )
        )

    def handoff(self, reason: HandoffReason) -> None:
        self.events.append(
            PastEvent(CallEventType.HANDOFF, self._tick(0.5, 1), {"reason": reason.value})
        )

    def end(self) -> datetime:
        ended = self._tick(1, 3)
        self.events.append(PastEvent(CallEventType.CALL_ENDED, ended, {"status": "completed"}))
        return ended


@dataclass
class _Clinic:
    zone: ZoneInfo
    services: dict[str, uuid.UUID]
    doctors: dict[str, uuid.UUID]
    leave: tuple[datetime, datetime]
    taken: dict[uuid.UUID, list[tuple[datetime, datetime]]]


class SampleClinicBuilder:
    """Fills an empty clinic. The same clinic for every guest, at that guest's own dates."""

    def __init__(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        owner_id: uuid.UUID,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._owner_id = owner_id
        self._now = now()
        self._rng = random.Random(2026)  # noqa: S311 - sample data, not security
        self._catalog = CatalogService(session, tenant_id)
        self._customers = CustomerService(session, tenant_id)
        self._calls = CallService(session, tenant_id)

    def _scheduling(self, as_of: datetime) -> SchedulingService:
        """Bookings are checked against `as_of`, so a call last week could book last week."""
        return SchedulingService(self._session, self._tenant_id, now=lambda: as_of)

    async def build(self) -> None:
        clinic = await self._catalog_and_hours()
        today = self._now.astimezone(clinic.zone).date()
        for days_ago, count in zip(
            range(len(CALLS_PER_DAY) - 1, -1, -1), CALLS_PER_DAY, strict=True
        ):
            for started in self._call_times(clinic, today - timedelta(days=days_ago), count):
                await self._a_call(clinic, started)
        await self._waiting_handoffs(clinic, today)
        await self._front_desk_bookings(clinic, today)

    # --- Services, doctors, hours, leave -------------------------------------------------

    async def _catalog_and_hours(self) -> _Clinic:
        zone = ZoneInfo(SAMPLE_TIMEZONE)
        services = {
            name: (
                await self._catalog.create_service(ServiceCreate(name=name, duration_minutes=m))
            ).id
            for name, m in SERVICES.items()
        }
        scheduling = self._scheduling(self._now)
        doctors: dict[str, uuid.UUID] = {}
        for doctor in DOCTORS:
            staff = await self._catalog.create_staff(StaffCreate(display_name=doctor.name))
            await self._catalog.set_staff_services(staff.id, [services[s] for s in doctor.services])
            shifts = [
                Shift(
                    weekday=day,
                    start_time=time.fromisoformat(start),
                    end_time=time.fromisoformat(end),
                )
                for days, start, end in doctor.shifts
                for day in days
            ]
            await scheduling.replace_hours(staff.id, shifts)
            doctors[doctor.name] = staff.id

        # Leave over the doctor's next two working days from tomorrow, so it shows on the
        # calendar and changes who callers can see.
        first, last = _next_working_days(self._now.astimezone(zone).date(), ON_LEAVE, 2)
        leave = (
            datetime.combine(first, time(), zone),
            datetime.combine(last + timedelta(days=1), time(), zone),
        )
        await scheduling.add_time_off(
            doctors[ON_LEAVE],
            TimeOffCreate(start=leave[0], end=leave[1], reason="Medical conference"),
        )
        return _Clinic(zone, services, doctors, leave, {staff: [] for staff in doctors.values()})

    def _call_times(self, clinic: _Clinic, day: date, count: int) -> list[datetime]:
        times = sorted(
            datetime.combine(
                day, time(self._rng.choice(CALL_HOURS), self._rng.randrange(0, 60)), clinic.zone
            )
            for _ in range(count)
        )
        # Nothing from the future, and a quiet few minutes before the guest arrived.
        return [moment for moment in times if moment < self._now - timedelta(minutes=10)]

    # --- Free times ----------------------------------------------------------------------

    def _free_slot(
        self, clinic: _Clinic, doctor: _Doctor, service: str, after: datetime
    ) -> datetime | None:
        """The first free start, on a half hour, in the doctor's hours a day or more ahead."""
        first_day = after.astimezone(clinic.zone).date() + timedelta(days=self._rng.randint(1, 3))
        for offset in range(10):
            slot = self._slot_on(clinic, doctor, service, first_day + timedelta(days=offset))
            if slot is not None:
                return slot
        return None

    def _slot_on(
        self, clinic: _Clinic, doctor: _Doctor, service: str, day: date
    ) -> datetime | None:
        """A random free start, on a half hour, in the doctor's hours on `day`."""
        minutes = SERVICES[service]
        staff = clinic.doctors[doctor.name]
        starts: list[datetime] = []
        for days, opens_at, closes_at in doctor.shifts:
            if day.isoweekday() not in days:
                continue
            moment = datetime.combine(day, time.fromisoformat(opens_at), clinic.zone)
            closes = datetime.combine(day, time.fromisoformat(closes_at), clinic.zone)
            while moment + timedelta(minutes=minutes) <= closes:
                starts.append(moment)
                moment += timedelta(minutes=30)
        self._rng.shuffle(starts)
        for slot in starts:
            finish = slot + timedelta(minutes=minutes)
            away = doctor.name == ON_LEAVE and slot < clinic.leave[1] and finish > clinic.leave[0]
            clash = any(slot < end and finish > begin for begin, end in clinic.taken[staff])
            if not away and not clash:
                return slot
        return None

    async def _book(
        self,
        clinic: _Clinic,
        *,
        doctor: _Doctor,
        service: str,
        start: datetime,
        patient: tuple[str, str],
        as_of: datetime,
        source: BookingSource,
        call_id: uuid.UUID | None = None,
    ) -> bool:
        staff = clinic.doctors[doctor.name]
        request = BookingCreate(
            staff_id=staff,
            service_id=clinic.services[service],
            start=start,
            customer=CustomerInput(name=patient[0], phone=patient[1]),
        )
        try:
            # A savepoint, so a booking that breaks a rule can't spoil the rest of the sample.
            async with self._session.begin_nested():
                await self._scheduling(as_of).create_booking(
                    request, source=source, call_id=call_id
                )
        except AppError:
            return False
        clinic.taken[staff].append((start, start + timedelta(minutes=SERVICES[service])))
        return True

    # --- Calls -----------------------------------------------------------------------------

    async def _a_call(self, clinic: _Clinic, started: datetime) -> None:
        roll = self._rng.random()
        if roll < 0.6:
            await self._booking_call(clinic, started)
        elif roll < 0.72:
            await self._handoff_call(started, self._rng.choice(HANDOFFS), waiting=False)
        elif roll < 0.82:
            await self._change_call(clinic, started, moved=True)
        elif roll < 0.88:
            await self._change_call(clinic, started, moved=False)
        else:
            await self._question_call(started)

    def _greeting(self, turns: _Turns) -> None:
        turns.agent(
            f"Hello, you've reached {SAMPLE_CLINIC_NAME}. How can I help you today?",
            replying=False,
        )

    async def _customer(self, patient: tuple[str, str]) -> uuid.UUID:
        customer = await self._customers.get_or_create(
            CustomerInput(name=patient[0], phone=patient[1])
        )
        return customer.id

    async def _booking_call(self, clinic: _Clinic, started: datetime) -> None:
        doctor = self._rng.choice(DOCTORS)
        service = self._rng.choice(doctor.services)
        slot = self._free_slot(clinic, doctor, service, started)
        if slot is None:
            await self._question_call(started)
            return
        patient = self._rng.choice(PATIENTS)
        local = slot.astimezone(clinic.zone)
        when = spoken_when(local)
        other = local + timedelta(minutes=30)
        turns = _Turns(started, self._rng)
        self._greeting(turns)
        turns.caller(f"Hi, I'd like to book {_article(service)} on {local:%A}, please.")
        turns.tool(
            "check_availability",
            {"service": service, "date": local.date().isoformat()},
            {
                "date": local.date().isoformat(),
                "staff": doctor.name,
                "times": [spoken_time(local), spoken_time(other)],
            },
        )
        turns.agent(
            f"{doctor.name} is free on {spoken_day(local.date())} at {spoken_time(local)} "
            f"or {spoken_time(other)}. Which would suit you?"
        )
        turns.caller(f"{spoken_time(local)}, please.")
        details = {
            "service": service,
            "staff": doctor.name,
            "start": local.isoformat(),
            "when": when,
        }
        turns.tool("hold_slot", {"start": local.isoformat()}, {"held": True, **details})
        turns.agent("May I have the patient's name?")
        turns.caller(f"It's {patient[0]}.")
        turns.agent(
            f"That's {service} with {doctor.name} on {when} for {patient[0]}. Shall I book it?"
        )
        turns.caller("Yes, please.")
        reference = uuid.uuid4().hex[:6]
        turns.tool(
            "confirm_booking",
            {},
            {"booking": reference, "status": "confirmed", "booked_for": patient[0], **details},
        )
        turns.agent(f"Done. {patient[0]} is booked with {doctor.name} on {when}. Anything else?")
        turns.caller("No, that's all. Thank you!")
        turns.agent("You're welcome. Have a good day!")
        ended = turns.end()
        call_id = await self._calls.add_past_call(
            PastCall(started, ended, patient[1], await self._customer(patient), turns.events)
        )
        await self._book(
            clinic,
            doctor=doctor,
            service=service,
            start=slot,
            patient=patient,
            as_of=started,
            source=BookingSource.AGENT,
            call_id=call_id,
        )

    async def _handoff_call(
        self,
        started: datetime,
        script: tuple[HandoffReason, str, str],
        *,
        waiting: bool,
    ) -> None:
        reason, asked, answered = script
        patient = self._rng.choice(PATIENTS)
        turns = _Turns(started, self._rng)
        self._greeting(turns)
        turns.caller(asked)
        turns.agent(answered)
        turns.handoff(reason)
        ended = turns.end()
        handed_at = turns.events[-2].at
        handoff = (
            PastHandoff(reason, handed_at)
            if waiting
            else PastHandoff(
                reason,
                handed_at,
                status=HandoffStatus.RESOLVED,
                resolved_at=ended + timedelta(minutes=self._rng.randint(5, 40)),
                assigned_user_id=self._owner_id,
                notes="Called the patient back.",
            )
        )
        await self._calls.add_past_call(
            PastCall(
                started, ended, patient[1], await self._customer(patient), turns.events, handoff
            )
        )

    async def _change_call(self, clinic: _Clinic, started: datetime, *, moved: bool) -> None:
        doctor = self._rng.choice(DOCTORS)
        service = self._rng.choice(doctor.services)
        patient = self._rng.choice(PATIENTS)
        when_at = started.astimezone(clinic.zone) + timedelta(days=self._rng.randint(2, 5))
        when_at = when_at.replace(hour=self._rng.choice((10, 11, 15, 16)), minute=0)
        when = spoken_when(when_at)
        details = {
            "booking": uuid.uuid4().hex[:6],
            "service": service,
            "staff": doctor.name,
            "when": when,
        }
        turns = _Turns(started, self._rng)
        self._greeting(turns)
        if moved:
            turns.caller(f"I need to move my {service.lower()} to {when_at:%A}, please.")
            turns.agent(f"I can move it to {when}. Shall I do that?")
            turns.caller("Yes, that works.")
            turns.tool("confirm_booking", {}, {"moved": True, "status": "confirmed", **details})
            turns.agent(f"Done. Your {service.lower()} with {doctor.name} is now on {when}.")
        else:
            turns.caller(f"I'd like to cancel my {service.lower()} appointment, please.")
            turns.agent(
                f"Your {service.lower()} with {doctor.name}, is that right? Shall I cancel it?"
            )
            turns.caller("Yes, please cancel it.")
            turns.tool("cancel_booking", {}, {"cancelled": True, "status": "cancelled", **details})
            turns.agent("It's cancelled. Call us any time to book again.")
        turns.caller("Thanks, bye.")
        turns.agent("Goodbye!", replying=False)
        ended = turns.end()
        await self._calls.add_past_call(
            PastCall(started, ended, patient[1], await self._customer(patient), turns.events)
        )

    async def _question_call(self, started: datetime) -> None:
        asked, answered = self._rng.choice(QUESTIONS)
        phone = f"+9198000002{self._rng.randrange(10, 99)}"
        turns = _Turns(started, self._rng)
        self._greeting(turns)
        turns.caller(asked)
        turns.agent(answered)
        turns.caller("Okay, thank you.")
        turns.agent("You're welcome. Goodbye!", replying=False)
        ended = turns.end()
        await self._calls.add_past_call(PastCall(started, ended, phone, None, turns.events))

    async def _waiting_handoffs(self, clinic: _Clinic, today: date) -> None:
        """Two callers waiting for staff right now, so the handoff queue has work in it."""
        opened = datetime.combine(today, time(), clinic.zone)
        for minutes_ago, script in ((80, HANDOFFS[0]), (25, HANDOFFS[1])):
            started = self._now - timedelta(minutes=minutes_ago)
            if started > opened:
                await self._handoff_call(started, script, waiting=True)

    async def _front_desk_bookings(self, clinic: _Clinic, today: date) -> None:
        """Appointments staff added on the dashboard, so today and the coming week look busy."""
        for offset in range(FRONT_DESK_DAYS):
            day = today + timedelta(days=offset)
            for doctor in DOCTORS:
                for _ in range(2 if offset == 0 else self._rng.randint(1, 2)):
                    service = self._rng.choice(doctor.services)
                    slot = self._slot_on(clinic, doctor, service, day)
                    if slot is None:
                        break
                    await self._book(
                        clinic,
                        doctor=doctor,
                        service=service,
                        start=slot,
                        patient=self._rng.choice(PATIENTS),
                        # Earlier today's visits were booked the day before.
                        as_of=min(self._now, slot - timedelta(days=1)),
                        source=BookingSource.DASHBOARD,
                    )
