"""The agent's tools: thin wrappers over the same services the REST API uses.

The model works with names, local times and short booking references, never with raw
ids. It cannot invent a record to act on: a booking reference only resolves among this
caller's own upcoming bookings, and a hold only among this call's own. Tenant, caller
and call come from CallContext, which the server builds and the model never sees.

Each tool runs in its own short transaction, so nothing is locked while the model thinks.
"""

import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from receptionist.core.db import tenant_transaction
from receptionist.core.errors import AppError, NotFoundError, SlotTakenError
from receptionist.integrations.llm.base import ToolDefinition
from receptionist.modules.agent.policies import (
    WEEKDAYS,
    any_staff_will_do,
    asks_the_name,
    asks_to_cancel,
    asks_to_move,
    callers_name,
    clock_times,
    coming,
    day_meant,
    day_part,
    is_own_name,
    mentions_a_day,
    mentions_a_person,
    mentions_time,
    names_a_date,
    people_named,
    says_when,
    spoken_day,
    tidy_name,
    usable_name,
    wanted_weekday,
    wants_someone_else,
    wants_the_other_one,
    was_said,
)
from receptionist.modules.agent.schemas import (
    CancelBookingArgs,
    CheckAvailabilityArgs,
    ConfirmBookingArgs,
    HandoffArgs,
    HoldSlotArgs,
    RescheduleArgs,
)
from receptionist.modules.calls.models import CallEventType
from receptionist.modules.calls.schemas import CallEventRead
from receptionist.modules.calls.service import CallService, HandoffService
from receptionist.modules.catalog.schemas import ServiceRead, StaffRead
from receptionist.modules.catalog.service import CatalogService
from receptionist.modules.customers.schemas import CustomerInput
from receptionist.modules.customers.service import CustomerService
from receptionist.modules.scheduling.schemas import BookingRead, BookingReschedule, SlotHoldRead
from receptionist.modules.scheduling.service import SLOT_HOLD_TTL, SchedulingService
from receptionist.modules.scheduling.slots import SLOT_STEP
from receptionist.modules.tenancy.service import TenancyService

logger = logging.getLogger(__name__)

BOOKING_REF_LENGTH = 8
_MOVE_DONE = "The move is done. Tell the caller. Do not book anything else."
_CANCEL_DONE = "It is cancelled. Tell the caller."
_STEP_TOOLS = {"hold_slot", "reschedule", "cancel_booking", "confirm_booking"}
_ASK_WHAT_TIME = (
    "This day has free times. Ask the caller what time suits them. Do not suggest a time yet."
)
_OFFER_THE_REST = (
    "Then tell them the remaining free_times that day, and ask which time suits them. Do not "
    "hold a time until they pick one."
)
_TAKEN = (
    "That time is already booked. Call check_availability with this date and time to get the "
    "remaining times that day."
)
_LET_THEM_CHOOSE = (
    "Tell the caller two or three of these times, near what they asked for, and let them "
    "choose. Do not hold a time until they pick one."
)

_ASK_TO_CONFIRM = (
    "Tell the caller the time in `when` and who it is with. If you don't know their name, ask what "
    "name to book it under; otherwise ask them to confirm. Then call confirm_booking with the name."
)
MAX_NAME_QUESTIONS = 2
_BOOKED = (
    "It is booked. Tell the caller the day, date and time in `when`, who it is with, and the name "
    "in `booked_for`."
)

Result = dict[str, Any]


class ToolError(AppError):
    """A problem the model can correct and explain, reported by machine-readable code."""

    status_code = 422

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.tool_code = code


@dataclass(frozen=True)
class CallContext:
    """Who and where this call is. Built by the server; the model cannot change it."""

    tenant_id: uuid.UUID
    call_id: uuid.UUID
    caller_phone: str | None
    customer_id: uuid.UUID | None


def booking_ref(booking_id: uuid.UUID) -> str:
    return str(booking_id)[:BOOKING_REF_LENGTH]


def _parse_local(value: str, timezone: ZoneInfo) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.strip().replace(" ", "T"))
    except ValueError as exc:
        raise ToolError("invalid_time", "Use the format YYYY-MM-DDTHH:MM.") from exc
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=timezone)


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ToolError("invalid_date", "Use the format YYYY-MM-DD.") from exc


def _parse_time(value: str) -> time:
    try:
        return time.fromisoformat(value.strip())
    except ValueError as exc:
        raise ToolError("invalid_time", "Use the format HH:MM.") from exc


def _local(moment: datetime, timezone: ZoneInfo) -> str:
    return moment.astimezone(timezone).strftime("%Y-%m-%dT%H:%M")


def _match_by_name(wanted: str, names: dict[str, uuid.UUID], kind: str) -> uuid.UUID:
    """Case-insensitive, and a unique part of a name is enough ("rao" finds "Dr. Rao")."""
    needle = wanted.strip().casefold()
    exact = [key for name, key in names.items() if name.casefold() == needle]
    if len(exact) == 1:
        return exact[0]
    partial = [key for name, key in names.items() if needle in name.casefold()]
    if len(partial) == 1:
        return partial[0]
    choices = ", ".join(sorted(names))
    raise ToolError(f"unknown_{kind}", f"No single {kind} matches that. Choose from: {choices}.")


def _spread_out(times: Sequence[datetime]) -> list[datetime]:
    """The first free start in each half hour of one local day, so never the whole 15-minute list.

    A shorter list cost real bookings. Keeping the earliest few hid the afternoon, and sampling
    across the day hid the very time callers had asked for, so the model picked the next one.
    """
    first_in_half_hour: dict[tuple[int, int], datetime] = {}
    for moment in sorted(set(times)):
        first_in_half_hour.setdefault((moment.hour, moment.minute // 30), moment)
    return list(first_in_half_hour.values())


def _the_day_meant(caller_words: str, day: date, today: date, *, first_look_up: bool) -> date:
    """The day to look up: the one the caller's words pin down, not the model's arithmetic.

    Models looked up Saturday the 12th for "Thursday", Monday the 11th for "next Friday" and
    Tuesday for "Not Monday, next Thursday". Only a turn's first look-up is moved: later ones
    may follow a tool's own advice ("try the same day next week"). Every one must still be
    the weekday the caller asked for.
    """
    pinned = day_meant(caller_words, today)
    if first_look_up and pinned is not None:
        return pinned
    said = wanted_weekday(caller_words)
    if said is None or said == day.weekday():
        return day
    if first_look_up and not names_a_date(caller_words):
        return coming(said, today)
    raise ToolError(
        "wrong_weekday",
        f"The caller said {WEEKDAYS[said]}, but {day.isoformat()} is a "
        f"{WEEKDAYS[day.weekday()]}. Use a {WEEKDAYS[said]} from the calendar.",
    )


def _time_said(caller_words: str, starts: Sequence[datetime], timezone: ZoneInfo) -> str | None:
    """The clock time the caller just named, when the model left it out (HH:MM), else None.

    A caller said "12 PM.", the model looked up the whole day without it, and offered the
    caller three times instead of the one they had asked for. "12" could be noon or midnight,
    so a time the clinic has free wins; otherwise one in the working day.
    """
    candidates = sorted(clock_times(caller_words))
    if not candidates:
        return None
    free = {start.astimezone(timezone).time().replace(tzinfo=None) for start in starts}
    in_hours = [(h, m) for h, m in candidates if time(h, m) in free]
    if len(in_hours) != 1:
        in_hours = [(h, m) for h, m in candidates if _DAYTIME_HOURS[0] <= h < _DAYTIME_HOURS[1]]
    if len(in_hours) != 1:
        return None
    hour, minute = in_hours[0]
    return f"{hour:02d}:{minute:02d}"


_DAYTIME_HOURS = (7, 21)


def _times_to_offer(caller_words: str, starts: Sequence[datetime], timezone: ZoneInfo) -> Result:
    """Times for the caller to choose from, kept to the part of the day they just named."""
    local_starts = [start.astimezone(timezone) for start in starts]
    part = day_part(caller_words)
    note = ""
    if part is not None and local_starts:
        name, first_hour, end_hour = part
        in_part = [start for start in local_starts if first_hour <= start.hour < end_hour]
        if in_part:
            local_starts = in_part
        else:
            note = f"Tell the caller nothing is free in the {name}. "
    times = [_local(start, timezone)[-5:] for start in _spread_out(local_starts)]
    return {"times": times, **({"next": f"{note}{_LET_THEM_CHOOSE}"} if times else {})}


def _spoken_time(moment: datetime) -> str:
    minutes = f":{moment.minute:02d}" if moment.minute else ""
    return f"{moment.hour % 12 or 12}{minutes} {'AM' if moment.hour < 12 else 'PM'}"


def _free_ranges(starts: Sequence[datetime], timezone: ZoneInfo) -> list[str]:
    """Every free start of a day, short enough to say: "9 AM to 11:30 AM", "2 PM to 4:30 PM"."""
    ranges: list[tuple[datetime, datetime]] = []
    for start in sorted(set(starts)):
        if ranges and start - ranges[-1][1] <= SLOT_STEP:
            ranges[-1] = (ranges[-1][0], start)
        else:
            ranges.append((start, start))
    spoken = [
        (_spoken_time(first.astimezone(timezone)), _spoken_time(last.astimezone(timezone)))
        for first, last in ranges
    ]
    return [first if first == last else f"{first} to {last}" for first, last in spoken]


def _when(moment: datetime, timezone: ZoneInfo) -> str:
    """ "Wednesday the 23rd at 3 PM": the day with its date, ready to say."""
    local = moment.astimezone(timezone)
    return f"{spoken_day(local.date())} at {_spoken_time(local)}"


@dataclass(frozen=True)
class StaffChoice:
    """Who the caller wants to see, among the people who offer one service."""

    staff_id: uuid.UUID | None  # None means anyone
    names: dict[uuid.UUID, str]  # everyone who offers the service
    must_ask: bool = False

    @property
    def several(self) -> bool:
        return len(self.names) > 1

    @property
    def question(self) -> str:
        return (
            f"{' and '.join(sorted(self.names.values()))} all offer this service. Ask the caller "
            "which one they want. Do not choose for them, and do not suggest a time yet."
        )


class ToolExecutor:
    """Runs the model's tool calls for one caller turn."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        context: CallContext,
        now: Callable[[], datetime],
    ) -> None:
        self._sessions = sessions
        self._context = context
        self._now = now
        self._asked_this_turn: str | None = None  # "hold", "move" or "cancel"
        self._asked_what_time = False
        self._doubted_cancel = False
        self._asked_which_staff: set[uuid.UUID] = set()
        self._look_ups = 0
        # A staff member found to be away this turn: (name, day, back on).
        self._away: tuple[str, date, date | None] | None = None

    def _one_kind_per_turn(self, kind: str) -> None:
        """A call asks about one change at a time, or a different one would silently replace it."""
        if self._asked_this_turn not in (None, kind):
            raise ToolError(
                "one_at_a_time",
                "Deal with one change at a time. Ask the caller about the first one now.",
            )

    async def execute(self, name: str, raw_arguments: dict[str, Any]) -> Result:
        """Always returns a structured result, so a bad call can never break the conversation."""
        handler = self._handlers().get(name)
        if handler is None:
            return _failure("unknown_tool", f"There is no tool called {name}.")
        args_type, action = handler
        try:
            arguments = args_type.model_validate(raw_arguments)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                for error in exc.errors()
            )
            return _failure("invalid_arguments", problems)
        try:
            return {"ok": True, **await action(arguments)}
        except ToolError as exc:
            return _failure(exc.tool_code, exc.message)
        except SlotTakenError as exc:
            return _failure(exc.code, _TAKEN)
        except AppError as exc:
            return _failure(exc.code, exc.message)
        except Exception:
            logger.exception("tool failed", extra={"tool": name})
            return _failure("tool_failed", "That didn't work. Please try something else.")

    def _handlers(
        self,
    ) -> dict[str, tuple[type[BaseModel], Callable[[Any], Awaitable[Result]]]]:
        return {
            "check_availability": (CheckAvailabilityArgs, self._check_availability),
            "hold_slot": (HoldSlotArgs, self._hold_slot),
            "confirm_booking": (ConfirmBookingArgs, self._confirm_booking),
            "reschedule": (RescheduleArgs, self._reschedule),
            "cancel_booking": (CancelBookingArgs, self._cancel_booking),
            "handoff_to_human": (HandoffArgs, self._handoff),
        }

    async def _catalog(
        self, session: AsyncSession
    ) -> tuple[list[ServiceRead], list[StaffRead], ZoneInfo]:
        tenant_id = self._context.tenant_id
        catalog = CatalogService(session, tenant_id)
        timezone = await TenancyService(session, tenant_id).timezone()
        return await catalog.list_services(), await catalog.list_staff(), timezone

    def _scheduling(self, session: AsyncSession) -> SchedulingService:
        return SchedulingService(session, self._context.tenant_id, now=self._now)

    async def _check_availability(self, args: CheckAvailabilityArgs) -> Result:
        day = _parse_date(args.date)
        async with tenant_transaction(self._sessions, self._context.tenant_id) as session:
            said = [
                str(turn["text"]) for turn in await self._logged(session, CallEventType.CALLER_TURN)
            ]
            latest = said[-1] if said else ""
            moving = any(asks_to_move(text) for text in said)
            day_said = moving or mentions_a_day(said)
            services, staff, timezone = await self._catalog(session)
            first_look_up = self._look_ups == 0
            self._look_ups += 1
            if day_said:
                # Every look-up, not just the first: when "Thursday" was full, a model offered
                # Friday instead without saying so.
                today = self._now().astimezone(timezone).date()
                day = _the_day_meant(latest, day, today, first_look_up=first_look_up)
                self._ensure_the_leave_is_told(day)
            service_id = _match_by_name(
                args.service, {s.name: s.id for s in services if s.is_active}, "service"
            )
            choice = await self._choose_staff(session, service_id, args.staff, staff, moving)
            result: Result = {"date": day.isoformat()} if day_said else {}
            if choice.must_ask:
                return {
                    **result,
                    "ask_which_staff": sorted(choice.names.values()),
                    "service": next(s.name for s in services if s.id == service_id),
                    "next": choice.question,
                }
            if not day_said:
                raise ToolError(
                    "ask_the_day",
                    "The caller has not said which day. Ask them which day suits them.",
                )
            staff_id = choice.staff_id
            scheduling = self._scheduling(session)
            found = await scheduling.availability(
                service_id, day, 1, staff_id, ignoring_call=self._context.call_id
            )
            starts = [slot.start for slot in found.slots]
            proposed = _parse_time(args.time) if args.time is not None else None
            # A move may need working out ("an hour later than my 10 o'clock"), so there the
            # model's time stands. Otherwise what the caller just said comes first.
            wanted = args.time if moving else None
            wanted = wanted or _time_said(latest, starts, timezone)
            if wanted is None and proposed is not None and day_part(latest) is None:
                # Told "afternoon", a model asked for 1 PM and held it, so its own idea of a
                # time only counts if it has come up in the call.
                heard = [*said, *await self._agent_words(session)]
                if mentions_time(heard, proposed.hour, proposed.minute):
                    wanted = args.time
            target = (
                datetime.combine(day, _parse_time(wanted), timezone).astimezone(UTC)
                if wanted is not None
                else None
            )
            taken = (
                target is not None
                and target not in starts
                and not moving
                and await scheduling.is_taken(
                    service_id, target, staff_id, ignoring_call=self._context.call_id
                )
            )
            ask_first = (
                target is None
                and bool(starts)
                and not moving
                and not says_when(said)
                and await self._should_ask_what_time(session)
            )
            others: list[datetime] = []
            others_free: list[str] = []
            chosen_is_busy = not starts or (target is not None and target not in starts)
            if staff_id is not None and choice.several and not moving and chosen_is_busy:
                everyone = await scheduling.availability(
                    service_id, day, 1, ignoring_call=self._context.call_id
                )
                free = [
                    slot
                    for slot in everyone.slots
                    if slot.staff_id != staff_id and (not starts or slot.start == target)
                ]
                others = [slot.start for slot in free]
                others_free = sorted({choice.names[slot.staff_id] for slot in free})
            # Whose day it is: the doctor asked for, or the only one who offers the service.
            whose = staff_id
            if whose is None and len(choice.names) == 1:
                whose = next(iter(choice.names))
            away = await scheduling.away_on(whose, day) if not starts and whose else None
        chosen = choice.names.get(staff_id) if staff_id is not None and choice.several else None
        if chosen is not None:
            result["staff"] = chosen
        with_chosen = f" with {chosen}" if chosen is not None else ""
        if ask_first:
            self._asked_what_time = True
            return {**result, "ask_time": True, "next": _ASK_WHAT_TIME}
        if target is None:
            result.update(_times_to_offer(latest, starts, timezone))
        else:
            result["requested_time_free"] = target in starts
            if target in starts:
                result["next"] = "Call hold_slot for this time before offering it."
            elif starts:
                result["free_times"] = _free_ranges(starts, timezone)
                asked_for = f"{_spoken_time(target.astimezone(timezone))}{with_chosen}"
                if taken:
                    result["already_booked"] = True
                    problem = f"Tell the caller {asked_for} is already booked."
                else:
                    problem = f"Tell the caller {asked_for} is not available that day."
                result["next"] = f"{problem} {_OFFER_THE_REST}"
                if others_free:
                    result["other_staff_free"] = others_free
                    result["next"] = (
                        f"{problem} Then ask if they want {' or '.join(others_free)} at "
                        f"{_spoken_time(target.astimezone(timezone))} instead, or one of the "
                        f"remaining free_times{with_chosen}. Do not hold a time until they choose."
                    )
        if not starts:
            result["note"] = "No free times on this date."
            same_day_next_week = day + timedelta(days=7)
            full = f"Tell the caller {spoken_day(day)} has no free times{with_chosen}."
            then_check = (
                f"Then check {WEEKDAYS[day.weekday()]} {same_day_next_week.isoformat()}, "
                "or ask which other day suits them."
            )
            if away is not None and whose is not None:
                # Never the reason for the leave: that's the staff member's business.
                name = choice.names.get(whose, "The doctor")
                result["note"] = f"{name} is away on this date."
                result["staff_away"] = name
                full = f"Tell the caller {name} is away on {spoken_day(day)}."
                if away.back_on is not None:
                    result["back_on"] = away.back_on.isoformat()
                    full += f" {name} is back on {spoken_day(away.back_on)}."
                    then_check = (
                        f"Then ask if {spoken_day(away.back_on)} suits them, or which other day"
                        " does. Do not look up another day until they answer."
                    )
                self._away = (name, day, away.back_on)
            result["next"] = f"{full} {then_check}"
            if others_free:
                result["other_staff_free"] = others_free
                result["other_staff_times"] = _free_ranges(others, timezone)
                result["next"] = (
                    f"{full} Then ask if they want {' or '.join(others_free)} that day instead, "
                    f"or another day{with_chosen}. Do not hold a time until they choose."
                )
        return result

    def _ensure_the_leave_is_told(self, day: date) -> None:
        """Told "Dr. Biwalkar is away today", a model looked up Monday at once and asked the
        caller what time on Monday, so they never heard she was away."""
        if self._away is None or self._away[1] == day:
            return
        name, away_day, back_on = self._away
        back = f" and back on {spoken_day(back_on)}" if back_on is not None else ""
        raise ToolError(
            "tell_the_caller_first",
            f"Tell the caller {name} is away on {spoken_day(away_day)}{back}, and ask which day "
            "suits them. Look up another day only after they answer.",
        )

    async def _choose_staff(
        self,
        session: AsyncSession,
        service_id: uuid.UUID,
        asked_for: str | None,
        staff: Sequence[StaffRead],
        moving: bool,
    ) -> StaffChoice:
        """Who the caller wants, from their own words before the model's.

        Asked once per call for each service: a caller who doesn't answer gets whoever is free.
        """
        offering = set(
            await CatalogService(session, self._context.tenant_id).staff_offering(service_id)
        )
        names = {s.id: s.display_name for s in staff if s.id in offering}
        if asked_for is not None and any_staff_will_do(asked_for, asked_which=True):
            asked_for = None
        asked_id = (
            _match_by_name(asked_for, {s.display_name: s.id for s in staff}, "staff")
            if asked_for
            else None
        )
        # Two people with one name can't be told apart by asking.
        if moving or len(set(names.values())) < 2:
            return StaffChoice(asked_id, names)
        ids = {name: key for key, name in names.items()}
        services = await CatalogService(session, self._context.tenant_id).list_services()
        service_name = next(s.name for s in services if s.id == service_id)
        events = await CallService(session, self._context.tenant_id).list_events(
            self._context.call_id
        )
        settled: uuid.UUID | None = None  # who the caller named, or was last looked up for them
        anyone = False
        asked = False
        settled_this_turn = False
        about_this_service = False
        last_reply: list[str] = []
        named_now: list[str] = []
        latest = ""
        for event in events:
            if event.type is CallEventType.AGENT_TURN:
                last_reply = people_named(str(event.payload["text"]), ids)
                asked = asked or len(last_reply) > 1
            elif event.type is CallEventType.CALLER_TURN:
                latest = str(event.payload["text"])
                named_now = people_named(latest, ids)
                settled_this_turn = len(named_now) == 1
                if settled_this_turn:
                    settled, anyone = ids[named_now[0]], False
                elif any_staff_will_do(latest, asked_which=len(last_reply) > 1):
                    settled, anyone = None, True
            elif event.type is CallEventType.TOOL_CALL:
                wanted = str(event.payload["args"].get("service", "")).strip().casefold()
                about_this_service = bool(wanted) and wanted in service_name.casefold()
            elif event.type is CallEventType.TOOL_RESULT:
                found = event.payload["result"]
                if about_this_service and found.get("staff") in ids and not anyone:
                    settled, settled_this_turn = ids[found["staff"]], True
                asked = asked or _asked_which_staff(found, names.values())
        if service_id in self._asked_which_staff or not (asked or anyone or settled):
            self._asked_which_staff.add(service_id)
            return StaffChoice(None, names, must_ask=True)
        if (
            settled is not None
            and not settled_this_turn
            and asked_id is None
            and len(names) == 2
            and wants_the_other_one(latest)
        ):
            settled = next(key for key in names if key != settled)
        # The model may switch only to someone the caller has just named, asked for, or been
        # offered. Otherwise a busy doctor was silently swapped for a free one.
        may_switch = (
            settled is None
            or wants_someone_else(latest)
            or (asked_id is not None and names.get(asked_id) in last_reply)
        )
        if asked_id is not None and not anyone and len(named_now) != 1 and may_switch:
            return StaffChoice(asked_id, names)
        if asked_id is not None and len(named_now) == 1 and wants_someone_else(latest):
            return StaffChoice(asked_id, names)  # "not Doctor Rao, the other one"
        return StaffChoice(settled, names)

    async def _agent_words(self, session: AsyncSession) -> list[str]:
        return [str(turn["text"]) for turn in await self._logged(session, CallEventType.AGENT_TURN)]

    async def _should_ask_what_time(self, session: AsyncSession) -> bool:
        """Once per call: a caller who can't answer is better off hearing some times."""
        if self._asked_what_time:
            return True
        results = await self._logged(session, CallEventType.TOOL_RESULT)
        return not any(entry["result"].get("ask_time") for entry in results)

    async def _hold_slot(self, args: HoldSlotArgs) -> Result:
        """Reserve one time for this call. A new hold replaces this call's earlier one."""
        self._one_kind_per_turn("hold")
        call_id = self._context.call_id
        async with tenant_transaction(self._sessions, self._context.tenant_id) as session:
            services, staff, timezone = await self._catalog(session)
            service_id = _match_by_name(
                args.service, {s.name: s.id for s in services if s.is_active}, "service"
            )
            if await self._moving_this_service(session, service_id):
                raise ToolError(
                    "use_reschedule",
                    "This caller is moving their booking. Call reschedule with the new time. "
                    "Do not book another one.",
                )
            start = _parse_local(args.start, timezone)
            await self._ensure_caller_chose(session, start, timezone)
            scheduling = self._scheduling(session)
            names = {member.id: member.display_name for member in staff}
            choice = await self._choose_staff(session, service_id, args.staff, staff, moving=False)
            if choice.must_ask:
                raise ToolError("ask_which_staff", choice.question)
            staff_id = choice.staff_id or await self._first_free_staff(
                session, service_id, start, timezone
            )
            hold = await scheduling.hold_slot(
                staff_id=staff_id,
                service_id=service_id,
                start=start,
                call_id=call_id,
                customer_id=self._context.customer_id,
            )
            await scheduling.release_other_holds(call_id, keep_hold_id=hold.id)
        self._asked_this_turn = "hold"
        return {
            "held": True,
            "start": _local(hold.start, timezone),
            "when": _when(hold.start, timezone),
            "service": next(s.name for s in services if s.id == service_id),
            "staff": names[hold.staff_id],
            "expires_in_seconds": int(SLOT_HOLD_TTL.total_seconds()),
            "next": _ASK_TO_CONFIRM,
        }

    async def _ensure_caller_chose(
        self, session: AsyncSession, start: datetime, timezone: ZoneInfo
    ) -> None:
        """Hold only a time the caller named, or one they have already heard offered.

        In live calls the model held the first free time itself and asked "does that work?",
        so callers never heard what else was free. Only the clock time is compared.
        """
        local = start.astimezone(timezone)
        callers = await self._logged(session, CallEventType.CALLER_TURN)
        said = [*(str(turn["text"]) for turn in callers), *await self._agent_words(session)]
        if not mentions_time(said, local.hour, local.minute):
            raise ToolError(
                "caller_has_not_chosen",
                "The caller has not chosen this time. Ask which day and time suit them, or tell "
                "them two or three free times near what they want, and let them pick one.",
            )

    async def _first_free_staff(
        self, session: AsyncSession, service_id: uuid.UUID, start: datetime, timezone: ZoneInfo
    ) -> uuid.UUID:
        """Whoever is free then. If nobody is, try the first, to get the precise reason why."""
        scheduling = self._scheduling(session)
        day = start.astimezone(timezone).date()
        found = await scheduling.availability(
            service_id, day, 1, ignoring_call=self._context.call_id
        )
        for slot in found.slots:
            if slot.start == start.astimezone(UTC):
                return slot.staff_id
        offering = await CatalogService(session, self._context.tenant_id).staff_offering(service_id)
        if not offering:
            raise ToolError("service_not_offered", "Nobody offers that service right now.")
        return offering[0]

    async def _moving_this_service(self, session: AsyncSession, service_id: uuid.UUID) -> bool:
        """Is this call about moving a booking of this service, which the caller still has?

        In testing, every unwanted second appointment came from a move that used hold_slot and
        confirm_booking instead. Usually the model had tried reschedule first, but not always, so
        the caller's own words count too. A second one on purpose is still possible on a call
        that isn't moving anything.
        """
        upcoming = await self._upcoming(session)
        if not any(booking.service_id == service_id for booking in upcoming):
            return False
        callers = await self._logged(session, CallEventType.CALLER_TURN)
        if any(asks_to_move(str(turn["text"])) for turn in callers):
            return True
        calls = await self._logged(session, CallEventType.TOOL_CALL)
        return any(call["tool"] == "reschedule" for call in calls)

    async def _logged(self, session: AsyncSession, event_type: CallEventType) -> list[Result]:
        """What this call has done so far. The log is the only state kept between turns."""
        calls = CallService(session, self._context.tenant_id)
        events = await calls.list_events(self._context.call_id)
        return [event.payload for event in events if event.type is event_type]

    async def _confirm_booking(self, args: ConfirmBookingArgs) -> Result:
        context = self._context
        if self._asked_this_turn is not None:
            raise ToolError(
                "confirmation_required", "Ask the caller to confirm this time, and wait for them."
            )
        if context.caller_phone is None or context.customer_id is None:
            raise ToolError("caller_unknown", "This caller has no usable phone number.")
        async with tenant_transaction(self._sessions, context.tenant_id) as session:
            scheduling = self._scheduling(session)
            step = await self._latest_step(session)
            waiting_for = step.get("awaiting_agreement")
            if waiting_for == "cancel":
                cancelling = await self._resolve_booking(session, step["booking"])
                return await self._finish_cancel(session, cancelling)
            hold = await self._hold_for_agreement(session, step)
            if hold is None:
                return await self._nothing_to_confirm(session, step)
            if waiting_for == "move":
                moving = await self._resolve_booking(session, step["booking"])
                return await self._finish_move(session, moving, hold)
            tenant = await TenancyService(session, context.tenant_id).get_tenant()
            name = await self._name_for_booking(session, args.name, tenant.name)
            keeps_own_name = await self._keeps_own_name(session, name, tenant.name)
            booking = await scheduling.confirm_hold(
                hold.id,
                call_id=context.call_id,
                customer=CustomerInput(
                    phone=context.caller_phone, name=None if keeps_own_name else name
                ),
                booked_for=name,
                idempotency_key=f"{context.call_id}:{hold.id}",
            )
            described = await self._describe(session, booking, already_booked=False)
            return {**described, "booked_for": booking.customer_name, "next": _BOOKED}

    async def _keeps_own_name(
        self, session: AsyncSession, name: str | None, clinic_name: str
    ) -> bool:
        """Booking for someone else ("No, it's for Sema") must not rename the caller.

        Their saved name changes only if they have none yet, or say it is theirs ("my name is").
        """
        if self._context.customer_id is None or name is None:
            return False
        saved = (
            await CustomerService(session, self._context.tenant_id).get(self._context.customer_id)
        ).name
        if usable_name(saved, clinic_name) is None:
            return False
        events = await CallService(session, self._context.tenant_id).list_events(
            self._context.call_id
        )
        return not is_own_name(name, spoken_turns(events))

    async def _name_for_booking(
        self, session: AsyncSession, given: str | None, clinic_name: str
    ) -> str | None:
        """The name staff will see. Asked for up to twice; after that the booking still goes on."""
        events = await CallService(session, self._context.tenant_id).list_events(
            self._context.call_id
        )
        turns = spoken_turns(events)
        name = tidy_name(usable_name(given, clinic_name))
        if name is not None and was_said(name, [text for who, text in turns if who == "caller"]):
            return name
        name = tidy_name(usable_name(callers_name(turns), clinic_name))
        if name is not None:
            return name
        if self._context.customer_id is not None:
            customers = CustomerService(session, self._context.tenant_id)
            saved = (await customers.get(self._context.customer_id)).name
            known = usable_name(saved, clinic_name)
            if known is not None:
                return known
        asked = sum(who == "agent" and asks_the_name(text) for who, text in turns)
        if asked < MAX_NAME_QUESTIONS:
            raise ToolError("ask_the_name", "Ask the caller what name to book it under.")
        return None

    async def _hold_for_agreement(self, session: AsyncSession, step: Result) -> SlotHoldRead | None:
        """The hold the caller just agreed to, taken again if it ran out while they were asked.

        A slow model can use up the whole hold between offering a time and hearing the answer.
        That only matters if someone else has taken the time meanwhile, and holding it again
        checks exactly that. The hold keeps a time for this caller; it isn't a deadline for them.
        """
        scheduling = self._scheduling(session)
        hold = await scheduling.live_hold_for_call(self._context.call_id)
        if hold is not None:
            return hold
        services, staff, timezone = await self._catalog(session)
        if step.get("awaiting_agreement") == "move":
            booking = await self._resolve_booking(session, step["booking"])
            return await self._hold_for_move(
                session, booking, _parse_local(step["start"], timezone)
            )
        if not step.get("held"):
            return None
        service_id = _match_by_name(
            await self._service_last_held(session), {s.name: s.id for s in services}, "service"
        )
        # Names aren't unique, and the log only has the name, so only look among those who offer it.
        catalog = CatalogService(session, self._context.tenant_id)
        offering = set(await catalog.staff_offering(service_id))
        named = [s.id for s in staff if s.display_name == step["staff"] and s.id in offering]
        if not named:
            raise ToolError("service_not_offered", "Nobody offers that service right now.")
        return await scheduling.hold_slot(
            staff_id=named[0],
            service_id=service_id,
            start=_parse_local(step["start"], timezone),
            call_id=self._context.call_id,
            customer_id=self._context.customer_id,
        )

    async def _service_last_held(self, session: AsyncSession) -> str:
        """The service named by the tool call behind this call's latest successful hold."""
        calls = CallService(session, self._context.tenant_id)
        asked: dict[str, Any] = {}
        held: dict[str, Any] = {}
        for event in await calls.list_events(self._context.call_id):
            if event.payload.get("tool") != "hold_slot":
                continue
            if event.type is CallEventType.TOOL_CALL:
                asked = event.payload["args"]
            elif event.payload["result"].get("ok"):
                held = asked
        return str(held["service"])

    async def _nothing_to_confirm(self, session: AsyncSession, step: Result) -> Result:
        """Say what is actually true, or the model tells the caller their time was lost."""
        if not step:
            raise ToolError(
                "nothing_held",
                "No time is held yet. Call hold_slot for the time the caller chose, "
                "then ask them to confirm.",
            )
        if step.get("status") == "cancelled":
            return {
                "booking": step["booking"],
                "status": "cancelled",
                "already_cancelled": True,
                "next": _CANCEL_DONE,
            }
        booking = await self._resolve_booking(session, step["booking"])
        described = await self._describe(session, booking, already_booked=True)
        return {**described, **({"next": step["next"]} if "next" in step else {})}

    async def _latest_step(self, session: AsyncSession) -> Result:
        """The result of the last thing this call offered or finished. Empty if there is none."""
        for entry in reversed(await self._logged(session, CallEventType.TOOL_RESULT)):
            if entry["tool"] in _STEP_TOOLS and entry["result"].get("ok"):
                return dict(entry["result"])
        return {}

    async def _upcoming(self, session: AsyncSession) -> list[BookingRead]:
        customer_id = self._context.customer_id
        if customer_id is None:
            return []
        return await self._scheduling(session).upcoming_for_customer(customer_id)

    async def _resolve_booking(self, session: AsyncSession, reference: str | None) -> BookingRead:
        """Only ever finds this caller's own upcoming bookings."""
        upcoming = await self._upcoming(session)
        if reference is None:
            if len(upcoming) == 1:
                return upcoming[0]
            if not upcoming:
                raise NotFoundError("This caller has no upcoming bookings.")
            raise ToolError("booking_required", "This caller has several bookings. Say which one.")
        needle = reference.strip().casefold().strip("[]")
        for booking in upcoming:
            if booking_ref(booking.id) == needle[:BOOKING_REF_LENGTH]:
                return booking
        raise NotFoundError("That is not one of this caller's upcoming bookings.")

    async def _describe(
        self, session: AsyncSession, booking: BookingRead, *, already_booked: bool
    ) -> Result:
        services, staff, timezone = await self._catalog(session)
        return {
            "booking": booking_ref(booking.id),
            "status": booking.status.value,
            "start": _local(booking.start, timezone),
            "when": _when(booking.start, timezone),
            "service": next(s.name for s in services if s.id == booking.service_id),
            "staff": next(s.display_name for s in staff if s.id == booking.staff_id),
            **({"already_booked": True} if already_booked else {}),
        }

    async def _reschedule(self, args: RescheduleArgs) -> Result:
        """Reserve the new time and ask. Nothing moves until the caller agrees on a later turn.

        A model once moved a booking to the wrong day, and the caller only found out afterwards.
        """
        self._one_kind_per_turn("move")
        context = self._context
        async with tenant_transaction(self._sessions, context.tenant_id) as session:
            scheduling = self._scheduling(session)
            booking = await self._resolve_booking(session, args.booking)
            timezone = await TenancyService(session, context.tenant_id).timezone()
            start = _parse_local(args.start, timezone).astimezone(UTC)
            if start == booking.start:
                raise ToolError(
                    "no_change",
                    f"The booking is already at {_local(booking.start, timezone)}. "
                    "Use the new time the caller asked for.",
                )
            agreed = await self._already_proposed(session, booking, start, timezone)
            if agreed is not None:
                return await self._finish_move(session, booking, agreed)
            hold = await self._hold_for_move(session, booking, start)
            await scheduling.release_other_holds(context.call_id, keep_hold_id=hold.id)
        self._asked_this_turn = "move"
        return {
            "awaiting_agreement": "move",
            "booking": booking_ref(booking.id),
            "start": _local(hold.start, timezone),
            "when": _when(hold.start, timezone),
            "expires_in_seconds": int(SLOT_HOLD_TTL.total_seconds()),
            "next": "Nothing has moved yet. Ask the caller to confirm, then call confirm_booking.",
        }

    async def _hold_for_move(
        self, session: AsyncSession, booking: BookingRead, start: datetime
    ) -> SlotHoldRead:
        return await self._scheduling(session).hold_slot(
            staff_id=booking.staff_id,
            service_id=booking.service_id,
            start=start,
            call_id=self._context.call_id,
            customer_id=self._context.customer_id,
            moving_booking_id=booking.id,
        )

    async def _already_proposed(
        self, session: AsyncSession, booking: BookingRead, start: datetime, timezone: ZoneInfo
    ) -> SlotHoldRead | None:
        """The hold for this exact move, if the caller has had a turn to answer it."""
        if self._asked_this_turn is not None:
            return None
        step = await self._latest_step(session)
        if (
            step.get("awaiting_agreement") != "move"
            or step["booking"] != booking_ref(booking.id)
            or step["start"] != _local(start, timezone)
        ):
            return None
        return await self._hold_for_agreement(session, step)

    async def _finish_move(
        self, session: AsyncSession, booking: BookingRead, hold: SlotHoldRead
    ) -> Result:
        scheduling = self._scheduling(session)
        # This call's own hold on the new time must not block its own move.
        await scheduling.release_holds_for_call(self._context.call_id)
        moved = await scheduling.reschedule_booking(
            booking.id,
            BookingReschedule(start=hold.start),
            idempotency_key=f"{self._context.call_id}:{hold.id}",
        )
        described = await self._describe(session, moved, already_booked=False)
        return {**described, "moved": True, "next": _MOVE_DONE}

    async def _cancel_booking(self, args: CancelBookingArgs) -> Result:
        """Ask first. Nothing is cancelled until the caller agrees on a later turn."""
        self._one_kind_per_turn("cancel")
        context = self._context
        async with tenant_transaction(self._sessions, context.tenant_id) as session:
            await self._ensure_asked_to_cancel(session)
            booking = await self._resolve_booking(session, args.booking)
            step = await self._latest_step(session)
            if (
                self._asked_this_turn is None
                and step.get("awaiting_agreement") == "cancel"
                and step["booking"] == booking_ref(booking.id)
            ):
                return await self._finish_cancel(session, booking)
            # The caller has moved on, so a time offered earlier is no longer being asked about.
            await self._scheduling(session).release_holds_for_call(context.call_id)
            described = await self._describe(session, booking, already_booked=False)
        self._asked_this_turn = "cancel"
        return {
            **described,
            "awaiting_agreement": "cancel",
            "next": "Nothing is cancelled yet. Ask the caller, then call confirm_booking.",
        }

    async def _ensure_asked_to_cancel(self, session: AsyncSession) -> None:
        """Checked once per call: after being asked, a caller may just say "yes"."""
        callers = await self._logged(session, CallEventType.CALLER_TURN)
        if asks_to_cancel(str(turn["text"]) for turn in callers):
            return
        results = await self._logged(session, CallEventType.TOOL_RESULT)
        asked = any(
            (entry["result"].get("error") or {}).get("code") == "not_asked_to_cancel"
            for entry in results
        )
        if asked and not self._doubted_cancel:
            return
        self._doubted_cancel = True
        raise ToolError(
            "not_asked_to_cancel",
            "The caller did not clearly say cancel. Ask if they want to book an appointment or "
            "cancel one. If they may have named a service, ask if they meant that service.",
        )

    async def _finish_cancel(self, session: AsyncSession, booking: BookingRead) -> Result:
        cancelled = await self._scheduling(session).cancel_booking(
            booking.id, idempotency_key=f"{self._context.call_id}:{booking.id}"
        )
        described = await self._describe(session, cancelled, already_booked=False)
        return {**described, "cancelled": True, "next": _CANCEL_DONE}

    async def _handoff(self, args: HandoffArgs) -> Result:
        context = self._context
        async with tenant_transaction(self._sessions, context.tenant_id) as session:
            if args.reason == "caller_request":
                said = await self._logged(session, CallEventType.CALLER_TURN)
                if not mentions_a_person(str(turn["text"]) for turn in said):
                    # A model once handed off a caller who had just said "12 p.m.".
                    raise ToolError(
                        "not_asked_for_a_person",
                        "The caller has not asked for a person. Answer what they just said.",
                    )
            await HandoffService(session, context.tenant_id).create_handoff(
                context.call_id, args.reason, args.note
            )
        return {"handed_off": True}


def spoken_turns(events: Iterable[CallEventRead]) -> list[tuple[str, str]]:
    """What was said, in order, as ("caller" or "agent", text)."""
    who = {CallEventType.CALLER_TURN: "caller", CallEventType.AGENT_TURN: "agent"}
    return [(who[e.type], str(e.payload["text"])) for e in events if e.type in who]


def _asked_which_staff(result: Result, names: Iterable[str]) -> bool:
    """Did this result tell the model to ask which of these people the caller wants?"""
    wanted = sorted(names)
    if result.get("ask_which_staff") == wanted:
        return True
    error = result.get("error") or {}
    return error.get("code") == "ask_which_staff" and all(
        name in error["message"] for name in wanted
    )


def _failure(code: str, message: str) -> Result:
    return {"ok": False, "error": {"code": code, "message": message}}


def _object(required: Sequence[str] = (), **properties: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "required": list(required), "properties": properties}


_TEXT = {"type": "string"}
_START = {"type": "string", "description": "YYYY-MM-DDTHH:MM"}
_BOOKING = {"type": "string", "description": "Id from the caller's bookings list"}

TOOL_DEFINITIONS = (
    ToolDefinition(
        "check_availability",
        "Find free times for a service on one date.",
        _object(
            ["service", "date"],
            service=_TEXT,
            date={"type": "string", "description": "YYYY-MM-DD"},
            staff=_TEXT,
            time={"type": "string", "description": "HH:MM, if the caller named a time"},
        ),
    ),
    ToolDefinition(
        "hold_slot",
        "Reserve a time for 2 minutes before asking the caller to confirm it.",
        _object(["service", "start"], service=_TEXT, start=_START, staff=_TEXT),
    ),
    ToolDefinition(
        "confirm_booking",
        "Book the held time, or finish a move or cancellation, only after the caller has agreed.",
        _object(name={"type": "string", "description": "Caller's name, if given"}),
    ),
    ToolDefinition(
        "reschedule",
        "Reserve a new time for one of the caller's bookings, before asking them to confirm.",
        _object(["start"], start=_START, booking=_BOOKING),
    ),
    ToolDefinition(
        "cancel_booking",
        "Start cancelling one of the caller's bookings, before asking them to confirm.",
        _object(booking=_BOOKING),
    ),
    ToolDefinition(
        "handoff_to_human",
        # A model once used this for a caller who had only said hello.
        "Pass the caller to staff. Only if they ask for a person, or you can't help them.",
        _object(
            ["reason"],
            reason={
                "type": "string",
                "enum": ["caller_request", "low_confidence", "repeated_misunderstanding"],
            },
        ),
    ),
)
