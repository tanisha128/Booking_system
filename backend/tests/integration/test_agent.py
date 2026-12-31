"""The agent loop with a scripted model: fast, repeatable, and needs no model server."""

import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from sqlalchemy import func, select
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import Range

from receptionist.core.config import Settings
from receptionist.core.db import create_engine, create_session_factory, tenant_transaction
from receptionist.core.errors import AppError
from receptionist.core.security import Role
from receptionist.integrations.llm.base import (
    ChatMessage,
    ChatResponse,
    LLMBadToolCallError,
    LLMError,
    ToolDefinition,
)
from receptionist.integrations.llm.fake import ScriptedLLM, say, tool_call
from receptionist.main import create_app
from receptionist.modules.agent.policies import (
    HUMAN_MESSAGE,
    LOW_CONFIDENCE_MESSAGE,
    SECOND_APPOINTMENT_MESSAGE,
    coming,
    spoken_day,
)
from receptionist.modules.agent.service import MAX_MODEL_STEPS_PER_TURN, AgentService
from receptionist.modules.agent.tools import booking_ref
from receptionist.modules.calls.models import CallEventType, Handoff, HandoffReason
from receptionist.modules.calls.schemas import CallEventRead
from receptionist.modules.calls.service import CallService
from receptionist.modules.catalog.models import Service, Staff, StaffService
from receptionist.modules.customers.models import Customer
from receptionist.modules.customers.schemas import CustomerInput
from receptionist.modules.customers.service import CustomerService
from receptionist.modules.scheduling.models import Booking, BookingSource, BookingStatus, TimeOff
from receptionist.modules.scheduling.schemas import BookingCreate, BookingRead
from receptionist.modules.scheduling.service import SchedulingService
from receptionist.modules.tenancy.models import Tenant
from tests.integration.api_helpers import auth, next_monday_at
from tests.integration.factories import (
    SeededTenant,
    Sessions,
    add_bookable_staff,
    only_offered_by_new_staff,
    random_e164,
    seed_tenant,
)

TEN_AM = next_monday_at(10)
TEN_LOCAL = TEN_AM.strftime("%Y-%m-%dT%H:%M")  # seeded tenants run on UTC
SERVICE = "Consultation"
# The app itself then asks "Shall I book it for Priya?", with no more help from the model.
HELD_AND_ASK = [tool_call("hold_slot", service=SERVICE, start=TEN_LOCAL)]


@pytest.fixture
async def tenant(app_sessions: Sessions) -> SeededTenant:
    tenant = await seed_tenant(app_sessions)
    await add_bookable_staff(app_sessions, tenant)
    await only_offered_by_new_staff(app_sessions, tenant)
    return tenant


@pytest.fixture
async def two_doctors(app_sessions: Sessions) -> SeededTenant:
    """Dr. Rao and Dr. Mehta both offer a consultation. Only Dr. Mehta works after Monday."""
    tenant = await seed_tenant(app_sessions)
    mehta = await add_bookable_staff(app_sessions, tenant)
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        member = await session.get(Staff, mehta)
        assert member is not None
        member.display_name = "Dr. Mehta"
    return tenant


async def _call(
    sessions: Sessions,
    tenant: SeededTenant,
    script: Sequence[ChatResponse | LLMError],
    phone: str | None = None,
    name: str | None = "Priya",
) -> tuple[AgentService, ScriptedLLM, uuid.UUID]:
    """`name` is what we already call this caller; None means they are asked for it."""
    phone = phone or random_e164()
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        customer = CustomerInput(phone=phone, name=name)
        await CustomerService(session, tenant.tenant_id).get_or_create(customer)
    llm = ScriptedLLM(script)
    agent = AgentService(sessions, llm, tenant.tenant_id)
    call = await agent.start_call(phone)
    return agent, llm, call.id


async def _events(
    sessions: Sessions, tenant: SeededTenant, call_id: uuid.UUID
) -> list[CallEventRead]:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        return await CallService(session, tenant.tenant_id).list_events(call_id)


async def _tool_results(
    sessions: Sessions, tenant: SeededTenant, call_id: uuid.UUID
) -> list[dict[str, object]]:
    events = await _events(sessions, tenant, call_id)
    return [e.payload["result"] for e in events if e.type is CallEventType.TOOL_RESULT]


async def _bookings_on_call(sessions: Sessions, tenant: SeededTenant, call_id: uuid.UUID) -> int:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        count = await session.scalar(
            select(func.count()).select_from(Booking).where(Booking.call_id == call_id)
        )
    return count or 0


async def _handoff_reason(
    sessions: Sessions, tenant: SeededTenant, call_id: uuid.UUID
) -> HandoffReason | None:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        reason: HandoffReason | None = await session.scalar(
            select(Handoff.reason).where(Handoff.call_id == call_id)
        )
    return reason


async def _existing_booking(
    sessions: Sessions, tenant: SeededTenant, phone: str, start: datetime = TEN_AM
) -> BookingRead:
    staff_id = await add_bookable_staff(sessions, tenant)
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        return await SchedulingService(session, tenant.tenant_id).create_booking(
            BookingCreate(
                staff_id=staff_id,
                service_id=tenant.service_id,
                start=start,
                customer=CustomerInput(phone=phone),
            ),
            source=BookingSource.DASHBOARD,
        )


# --- A normal conversation ----------------------------------------------------------


async def test_booking_takes_a_hold_then_the_callers_agreement(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10]),
            *HELD_AND_ASK,
            tool_call("confirm_booking", name="Priya"),
        ],
    )

    first = await agent.handle_turn(call_id, "A consultation on Monday at 10 please")
    assert await _bookings_on_call(app_sessions, tenant, call_id) == 0
    second = await agent.handle_turn(call_id, "Yes please")

    assert first.text.endswith("at 10 AM. Shall I book it for Priya?")
    assert second.text.endswith(
        "at 10 AM is booked for Priya. Is there anything else I can help with?"
    )
    assert await _bookings_on_call(app_sessions, tenant, call_id) == 1


async def test_every_turn_tool_call_result_and_latency_is_logged(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(app_sessions, tenant, HELD_AND_ASK)

    await agent.handle_turn(call_id, "A consultation at 10")

    events = await _events(app_sessions, tenant, call_id)
    assert [e.type.value for e in events] == [
        "call_started",
        "caller_turn",
        "tool_call",
        "tool_result",
        "agent_turn",
    ]
    assert events[1].payload == {"text": "A consultation at 10"}
    assert events[2].payload["tool"] == "hold_slot"
    assert events[3].payload["result"]["ok"] is True
    assert events[3].latency_ms is not None
    assert events[4].latency_ms is not None


async def test_history_is_rebuilt_from_the_log_each_turn(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, llm, call_id = await _call(app_sessions, tenant, [*HELD_AND_ASK, say("Sure.")])

    await agent.handle_turn(call_id, "A consultation at 10")
    await agent.handle_turn(call_id, "Thanks")

    roles = [message.role for message in llm.requests[-1]]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "user"]
    assert llm.requests[-1][1].content == "A consultation at 10"


async def test_tool_time_stays_inside_the_budget(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Requirement 3: tool calls return in under about 300ms."""
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10]),
            *HELD_AND_ASK,
        ],
    )

    await agent.handle_turn(call_id, "A consultation on Monday at 10")

    events = await _events(app_sessions, tenant, call_id)
    results = [e for e in events if e.type is CallEventType.TOOL_RESULT]
    assert len(results) == 2
    assert all(e.latency_ms is not None and e.latency_ms < 300 for e in results)


# --- Server-side identity: what the model cannot do ---------------------------------


async def test_the_model_cannot_name_a_tenant_or_a_caller(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    other = await seed_tenant(app_sessions)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call(
                "cancel_booking",
                booking=booking_ref(other.booking_id),
                tenant_id=str(other.tenant_id),
                customer_id=str(other.customer_id),
            ),
            say("Sorry."),
        ],
    )

    await agent.handle_turn(call_id, "Cancel it")

    [result] = await _tool_results(app_sessions, tenant, call_id)
    assert result["error"]["code"] == "invalid_arguments"  # type: ignore[index]


async def test_tool_context_comes_from_the_server_not_the_prompt(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, llm, call_id = await _call(app_sessions, tenant, [say("Hello!")])

    await agent.handle_turn(call_id, "Hi, I have a question")

    system = llm.requests[0][0].content
    assert str(tenant.tenant_id) not in system
    assert str(call_id) not in system


async def test_a_caller_cannot_touch_someone_elses_booking(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    theirs = await _existing_booking(app_sessions, tenant, random_e164())
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [tool_call("cancel_booking", booking=booking_ref(theirs.id)), say("Sorry.")],
    )

    await agent.handle_turn(call_id, "Cancel Rahul's appointment")

    [result] = await _tool_results(app_sessions, tenant, call_id)
    assert result["error"]["code"] == "not_found"  # type: ignore[index]
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        saved = await session.get(Booking, theirs.id)
    assert saved is not None
    assert saved.status is BookingStatus.CONFIRMED


async def test_another_tenants_booking_cannot_be_reached(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    other = await seed_tenant(app_sessions)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [tool_call("cancel_booking", booking=booking_ref(other.booking_id)), say("Sorry.")],
    )

    await agent.handle_turn(call_id, "Cancel it")

    [result] = await _tool_results(app_sessions, tenant, call_id)
    assert result["error"]["code"] == "not_found"  # type: ignore[index]


async def test_a_booking_needs_the_caller_to_agree_on_a_later_turn(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Even if the model holds and confirms at once, the code makes it ask first."""
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("hold_slot", service=SERVICE, start=TEN_LOCAL),
            tool_call("confirm_booking"),
            say("Shall I book it?"),
        ],
    )

    await agent.handle_turn(call_id, "Can I have a consultation at 10?")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert results[1]["error"]["code"] == "confirmation_required"  # type: ignore[index]
    assert await _bookings_on_call(app_sessions, tenant, call_id) == 0


async def test_a_new_hold_replaces_the_calls_earlier_one(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    later = (TEN_AM + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M")
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            *HELD_AND_ASK,
            tool_call("hold_slot", service=SERVICE, start=later),
            tool_call("confirm_booking"),
            say("Booked."),
        ],
    )

    await agent.handle_turn(call_id, "10 please")
    await agent.handle_turn(call_id, "Actually 1pm")
    await agent.handle_turn(call_id, "Yes")

    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        starts = (
            await session.scalars(select(Booking.starts_at).where(Booking.call_id == call_id))
        ).all()
    assert [start.astimezone(UTC) for start in starts] == [TEN_AM + timedelta(hours=3)]


async def test_confirming_twice_returns_the_same_booking(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            *HELD_AND_ASK,
            tool_call("confirm_booking"),
            tool_call("confirm_booking"),
            say("Already booked."),
        ],
    )

    for text in ("10 please", "Yes", "Yes, book it"):
        await agent.handle_turn(call_id, text)

    results = await _tool_results(app_sessions, tenant, call_id)
    assert results[-1]["already_booked"] is True
    assert await _bookings_on_call(app_sessions, tenant, call_id) == 1


# --- Machine-readable errors --------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        ({"service": SERVICE}, "invalid_arguments"),
        ({"service": "MRI scan", "start": TEN_LOCAL}, "unknown_service"),
        ({"service": SERVICE, "start": "tomorrowish"}, "invalid_time"),
        (
            {"service": SERVICE, "start": next_monday_at(20).strftime("%Y-%m-%dT%H:%M")},
            "outside_hours",
        ),
        ({"service": SERVICE, "start": "2020-01-06T10:00"}, "in_the_past"),
        ({"service": SERVICE, "start": TEN_LOCAL, "staff": "Dr Nobody"}, "unknown_staff"),
    ],
)
async def test_tool_errors_reach_the_model_as_codes(
    arguments: dict[str, str], code: str, app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, llm, call_id = await _call(
        app_sessions, tenant, [tool_call("hold_slot", **arguments), say("Sorry about that.")]
    )

    reply = await agent.handle_turn(call_id, "Book it for 10am, or 8pm if that's easier")

    assert reply.text == "Sorry about that."
    assert code in llm.requests[-1][-1].content


async def test_a_taken_slot_reaches_the_model_as_slot_taken(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    staff_id = await add_bookable_staff(app_sessions, tenant)
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        await SchedulingService(session, tenant.tenant_id).create_booking(
            BookingCreate(
                staff_id=staff_id,
                service_id=tenant.service_id,
                start=TEN_AM,
                customer=CustomerInput(phone=random_e164()),
            ),
            source=BookingSource.DASHBOARD,
        )
    other_staff = await _staff_name(app_sessions, tenant, staff_id)
    agent, llm, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("hold_slot", service=SERVICE, start=TEN_LOCAL, staff=other_staff),
            say("Sorry."),
        ],
    )

    await agent.handle_turn(call_id, f"10 please, with {other_staff}")

    assert "slot_taken" in llm.requests[-1][-1].content


async def _staff_name(sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID) -> str:
    """add_staff names people 'Staff 0', so give this one a unique name to pick them out."""
    name = f"Person {staff_id.hex[:8]}"
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        staff = await session.get(Staff, staff_id)
        assert staff is not None
        staff.display_name = name
    return name


async def test_an_unknown_tool_does_not_break_the_call(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(
        app_sessions, tenant, [tool_call("delete_everything"), say("Sorry.")]
    )

    reply = await agent.handle_turn(call_id, "Hi, I have a question")

    assert reply.text == "Sorry."


# --- Moving and cancelling ----------------------------------------------------------


async def test_the_caller_can_move_their_only_booking(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    booked = await _existing_booking(app_sessions, tenant, phone)
    later = booked.start + timedelta(hours=2)
    agent, llm, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("reschedule", start=later.strftime("%Y-%m-%dT%H:%M")),
            say("Shall I move it to noon?"),
            tool_call("confirm_booking"),
            say("Moved."),
        ],
        phone,
    )

    await agent.handle_turn(call_id, "Move it to noon")
    assert await _callers_bookings(app_sessions, tenant, phone) == [booked.start]
    await agent.handle_turn(call_id, "Yes please")

    assert booking_ref(booked.id) in llm.requests[0][0].content
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        saved = await session.get(Booking, booked.id)
    assert saved is not None
    assert saved.starts_at.astimezone(UTC) == later
    results = await _tool_results(app_sessions, tenant, call_id)
    assert results[-1]["moved"] is True
    assert "Do not book" in str(results[-1]["next"])


async def test_the_caller_can_cancel_their_only_booking(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    booked = await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [tool_call("cancel_booking"), say("Cancel it?"), *AGREE_TO_CANCEL],
        phone,
    )

    await agent.handle_turn(call_id, "Cancel it")
    assert await _callers_bookings(app_sessions, tenant, phone) == [booked.start]
    await agent.handle_turn(call_id, "Yes")

    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        saved = await session.get(Booking, booked.id)
    assert saved is not None
    assert saved.status is BookingStatus.CANCELLED
    results = await _tool_results(app_sessions, tenant, call_id)
    assert results[0]["awaiting_agreement"] == "cancel"
    assert "Ask the caller" in str(results[0]["next"])
    assert results[-1]["cancelled"] is True
    assert "cancelled" in str(results[-1]["next"])


async def test_several_bookings_must_be_told_apart(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    await _existing_booking(app_sessions, tenant, phone, TEN_AM + timedelta(days=1))
    agent, _, call_id = await _call(
        app_sessions, tenant, [tool_call("cancel_booking"), say("Which one?")], phone
    )

    await agent.handle_turn(call_id, "Cancel it")

    [result] = await _tool_results(app_sessions, tenant, call_id)
    assert result["error"]["code"] == "booking_required"  # type: ignore[index]


# --- A move never turns into a second appointment -----------------------------------
#
# Each of these replays what real models did in the evals. A scripted model is enough,
# because the protection has to hold whatever the model decides to do.


async def _callers_bookings(sessions: Sessions, tenant: SeededTenant, phone: str) -> list[datetime]:
    """When this caller's confirmed appointments start, in order."""
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        starts = await session.scalars(
            select(Booking.starts_at)
            .join(Customer, Customer.id == Booking.customer_id)
            .where(Customer.phone_e164 == phone, Booking.status == BookingStatus.CONFIRMED)
            .order_by(Booking.starts_at)
        )
        return [start.astimezone(UTC) for start in starts.all()]


async def _has_live_hold(sessions: Sessions, tenant: SeededTenant, call_id: uuid.UUID) -> bool:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        scheduling = SchedulingService(session, tenant.tenant_id)
        return await scheduling.live_hold_for_call(call_id) is not None


async def _let_holds_lapse(sessions: Sessions, tenant: SeededTenant, call_id: uuid.UUID) -> None:
    """As if the model took longer than the hold lasts, which really happened on a CPU."""
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        await session.execute(
            sql_text(
                "UPDATE slot_holds SET created_at = now() - interval '1 hour', "
                "expires_at = now() - interval '1 minute' WHERE call_id = :call"
            ),
            {"call": call_id},
        )


async def _someone_else_books(
    sessions: Sessions, tenant: SeededTenant, staff_id: uuid.UUID, start: datetime
) -> None:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        await SchedulingService(session, tenant.tenant_id).create_booking(
            BookingCreate(
                staff_id=staff_id,
                service_id=tenant.service_id,
                start=start,
                customer=CustomerInput(phone=random_e164()),
            ),
            source=BookingSource.DASHBOARD,
        )


async def _add_other_service(sessions: Sessions, tenant: SeededTenant, name: str) -> None:
    """A second service, offered by a new member of staff."""
    staff_id = await add_bookable_staff(sessions, tenant)
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        service = Service(tenant_id=tenant.tenant_id, name=name, duration_minutes=30)
        session.add(service)
        await session.flush()
        session.add(
            StaffService(tenant_id=tenant.tenant_id, staff_id=staff_id, service_id=service.id)
        )


def _code(result: dict[str, object]) -> str:
    error = result["error"]
    assert isinstance(error, dict)
    return str(error["code"])


NOON = TEN_AM + timedelta(hours=2)
NOON_LOCAL = NOON.strftime("%Y-%m-%dT%H:%M")
AFTER_HOURS_LOCAL = next_monday_at(20).strftime("%Y-%m-%dT%H:%M")
TWO_PM = TEN_AM + timedelta(hours=4)
TWO_PM_LOCAL = TWO_PM.strftime("%Y-%m-%dT%H:%M")
OFFER_NOON = [tool_call("reschedule", start=NOON_LOCAL), say("Shall I move it to noon?")]
AGREE_TO_MOVE = [tool_call("confirm_booking"), say("Moved.")]
ASK_TO_CANCEL = [tool_call("cancel_booking"), say("Shall I cancel it?")]
AGREE_TO_CANCEL = [tool_call("confirm_booking"), say("Cancelled.")]


async def test_a_move_cannot_be_agreed_in_the_same_turn(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [tool_call("reschedule", start=NOON_LOCAL), tool_call("confirm_booking"), say("Well?")],
        phone,
    )

    await agent.handle_turn(call_id, "Move it to noon")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert _code(results[-1]) == "confirmation_required"
    assert await _callers_bookings(app_sessions, tenant, phone) == [TEN_AM]


async def test_a_caller_who_says_no_keeps_their_booking(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions, tenant, [*OFFER_NOON, say("No problem, I've left it as it is.")], phone
    )

    await agent.handle_turn(call_id, "Move it to noon")
    assert await _has_live_hold(app_sessions, tenant, call_id)
    await agent.handle_turn(call_id, "No, leave it")
    await agent.end_call(call_id)

    assert await _callers_bookings(app_sessions, tenant, phone) == [TEN_AM]
    assert not await _has_live_hold(app_sessions, tenant, call_id)


async def test_saying_it_moved_before_the_caller_agreed_is_a_false_claim(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("reschedule", start=NOON_LOCAL),
            say("Your appointment has been moved."),
            say("Shall I move it to noon?"),
            say("Your appointment has been moved."),
            say("I still need your yes."),
        ],
        phone,
    )

    same_turn = await agent.handle_turn(call_id, "Move it to noon")
    later_turn = await agent.handle_turn(call_id, "Hmm, let me think")

    assert same_turn.text == "Shall I move it to noon?"
    assert later_turn.text == "I still need your yes."
    assert await _callers_bookings(app_sessions, tenant, phone) == [TEN_AM]


@pytest.mark.parametrize(
    ("offer", "claim", "expected"),
    [
        (tool_call("reschedule", start=NOON_LOCAL), "It has been moved. Okay?", "not happened yet"),
        (tool_call("cancel_booking"), "It has been cancelled. Okay?", "nothing has been cancelled"),
    ],
    ids=["move", "cancel"],
)
async def test_the_correction_says_what_is_still_waiting_for_a_yes(
    offer: ChatResponse, claim: str, expected: str, app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Seen on a real model: it kept claiming until told exactly what to ask instead."""
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, llm, call_id = await _call(
        app_sessions, tenant, [offer, say(claim), say("Shall I go ahead?")], phone
    )

    reply = await agent.handle_turn(call_id, "Please change it, or cancel it")

    assert reply.text == "Shall I go ahead?"
    correction = llm.requests[-1][-1]
    assert correction.role == "system"
    assert expected in correction.content.lower()


@pytest.mark.parametrize(
    ("offer", "claim", "question"),
    [
        (
            tool_call("reschedule", start=NOON_LOCAL),
            "It has been moved. Okay?",
            f"Shall I move your appointment to {NOON:%A %d %B at %H:%M}?",
        ),
        (
            tool_call("cancel_booking"),
            "It has been cancelled. Okay?",
            f"Shall I cancel your appointment on {TEN_AM:%A %d %B at %H:%M}?",
        ),
    ],
    ids=["move", "cancel"],
)
async def test_a_model_that_keeps_claiming_gets_the_question_asked_for_it(
    offer: ChatResponse,
    claim: str,
    question: str,
    app_sessions: Sessions,
    tenant: SeededTenant,
) -> None:
    """Seen on a real model. The caller hears the question, and the yes still works."""
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [offer, say(claim), say(claim), tool_call("confirm_booking"), say("All done.")],
        phone,
    )

    reply = await agent.handle_turn(call_id, "Please change it, or cancel it")

    assert reply.text == question
    assert reply.handed_off is False
    assert await _callers_bookings(app_sessions, tenant, phone) == [TEN_AM]
    await agent.handle_turn(call_id, "Yes")
    assert await _callers_bookings(app_sessions, tenant, phone) != [TEN_AM]


async def test_a_failed_step_does_not_clear_the_question_still_waiting(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Noon was offered and 8pm failed, so moving to noon is still what's being asked."""
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, llm, call_id = await _call(
        app_sessions,
        tenant,
        [
            *OFFER_NOON,
            tool_call("reschedule", start=AFTER_HOURS_LOCAL),
            say("It has been moved."),
            say("Shall I go ahead with noon?"),
        ],
        phone,
    )

    await agent.handle_turn(call_id, "Move it to noon")
    await agent.handle_turn(call_id, "Or could it be 8pm?")

    assert "not happened yet" in llm.requests[-1][-1].content


async def test_the_correction_is_also_specific_on_a_later_turn(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, llm, call_id = await _call(
        app_sessions,
        tenant,
        [*OFFER_NOON, say("It has been moved."), say("Shall I go ahead?")],
        phone,
    )

    await agent.handle_turn(call_id, "Move it to noon")
    await agent.handle_turn(call_id, "Hmm, let me think")

    assert "not happened yet" in llm.requests[-1][-1].content


async def test_with_nothing_waiting_the_correction_stays_general(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, llm, call_id = await _call(
        app_sessions, tenant, [say("It has been moved."), say("What would you like?")]
    )

    await agent.handle_turn(call_id, "Hello, I want to book")

    assert "no booking has been changed" in llm.requests[-1][-1].content


async def test_an_earlier_change_does_not_excuse_claiming_a_later_one(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """The first booking is real. The move after it hasn't happened yet."""
    phone = random_e164()
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            *HELD_AND_ASK,
            tool_call("confirm_booking"),
            tool_call("reschedule", start=NOON_LOCAL),
            say("It has been moved to noon."),
            say("Shall I move it to noon?"),
        ],
        phone,
    )

    for text in ("10 please", "Yes"):
        await agent.handle_turn(call_id, text)
    reply = await agent.handle_turn(call_id, "Make it noon instead")

    assert reply.text == "Shall I move it to noon?"
    assert await _callers_bookings(app_sessions, tenant, phone) == [TEN_AM]


async def test_a_true_claim_goes_through_once_a_move_has_finished(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [*OFFER_NOON, tool_call("confirm_booking"), say("It has been moved to noon.")],
        phone,
    )

    await agent.handle_turn(call_id, "Move it to noon")
    reply = await agent.handle_turn(call_id, "Yes")

    assert reply.text == "It has been moved to noon."


async def test_repeating_the_same_move_on_a_later_turn_finishes_it(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [*OFFER_NOON, tool_call("reschedule", start=NOON_LOCAL), say("Moved.")],
        phone,
    )

    await agent.handle_turn(call_id, "Move it to noon")
    await agent.handle_turn(call_id, "Yes")

    assert await _callers_bookings(app_sessions, tenant, phone) == [NOON]
    assert not await _has_live_hold(app_sessions, tenant, call_id)


async def test_repeating_the_move_in_the_same_turn_does_not_finish_it(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [tool_call("reschedule", start=NOON_LOCAL), *OFFER_NOON],
        phone,
    )

    await agent.handle_turn(call_id, "Move it to noon")

    assert await _callers_bookings(app_sessions, tenant, phone) == [TEN_AM]


async def test_a_new_time_replaces_the_one_offered(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            *OFFER_NOON,
            tool_call("reschedule", start=TWO_PM_LOCAL),
            say("2pm then?"),
            *AGREE_TO_MOVE,
        ],
        phone,
    )

    await agent.handle_turn(call_id, "Move it to noon")
    await agent.handle_turn(call_id, "Actually 2pm")
    assert await _callers_bookings(app_sessions, tenant, phone) == [TEN_AM]
    await agent.handle_turn(call_id, "Yes")

    assert await _callers_bookings(app_sessions, tenant, phone) == [TWO_PM]


async def test_the_same_time_for_another_booking_is_a_new_question(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """ "Yes" to moving one appointment must not move a different one to that time."""
    phone = random_e164()
    first = await _existing_booking(app_sessions, tenant, phone)
    second = await _existing_booking(app_sessions, tenant, phone, TEN_AM + timedelta(days=1))
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("reschedule", start=NOON_LOCAL, booking=booking_ref(first.id)),
            say("Move the first?"),
            tool_call("reschedule", start=NOON_LOCAL, booking=booking_ref(second.id)),
            say("Move the second?"),
        ],
        phone,
    )

    await agent.handle_turn(call_id, "Move my first one to noon")
    await agent.handle_turn(call_id, "Sorry, the second one")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert results[-1]["awaiting_agreement"] == "move"
    assert results[-1]["booking"] == booking_ref(second.id)
    assert await _callers_bookings(app_sessions, tenant, phone) == [first.start, second.start]


async def test_a_short_move_can_overlap_its_own_old_time(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    fifteen_later = TEN_AM + timedelta(minutes=15)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("reschedule", start=fifteen_later.strftime("%Y-%m-%dT%H:%M")),
            say("10:15 then?"),
            *AGREE_TO_MOVE,
        ],
        phone,
    )

    await agent.handle_turn(call_id, "Fifteen minutes later please")
    await agent.handle_turn(call_id, "Yes")

    assert await _callers_bookings(app_sessions, tenant, phone) == [fifteen_later]


async def test_a_move_offered_to_someone_elses_time_is_refused_straight_away(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    booked = await _existing_booking(app_sessions, tenant, phone)
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        await SchedulingService(session, tenant.tenant_id).create_booking(
            BookingCreate(
                staff_id=booked.staff_id,
                service_id=tenant.service_id,
                start=NOON,
                customer=CustomerInput(phone=random_e164()),
            ),
            source=BookingSource.DASHBOARD,
        )
    agent, _, call_id = await _call(
        app_sessions, tenant, [tool_call("reschedule", start=NOON_LOCAL), say("Sorry.")], phone
    )

    await agent.handle_turn(call_id, "Move it to noon")

    [result] = await _tool_results(app_sessions, tenant, call_id)
    assert _code(result) == "slot_taken"
    assert not await _has_live_hold(app_sessions, tenant, call_id)


async def test_the_offered_time_is_kept_from_other_callers(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    booked = await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(app_sessions, tenant, OFFER_NOON, phone)

    await agent.handle_turn(call_id, "Move it to noon")

    with pytest.raises(AppError) as taken:
        async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
            await SchedulingService(session, tenant.tenant_id).create_booking(
                BookingCreate(
                    staff_id=booked.staff_id,
                    service_id=tenant.service_id,
                    start=NOON,
                    customer=CustomerInput(phone=random_e164()),
                ),
                source=BookingSource.DASHBOARD,
            )
    assert taken.value.code == "slot_taken"


async def test_a_move_still_happens_if_its_hold_ran_out_and_the_time_is_free(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(app_sessions, tenant, [*OFFER_NOON, *AGREE_TO_MOVE], phone)

    await agent.handle_turn(call_id, "Move it to noon")
    await _let_holds_lapse(app_sessions, tenant, call_id)
    await agent.handle_turn(call_id, "Yes")

    assert await _callers_bookings(app_sessions, tenant, phone) == [NOON]
    assert not await _has_live_hold(app_sessions, tenant, call_id)


async def test_repeating_a_move_still_finishes_it_if_its_hold_ran_out(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [*OFFER_NOON, tool_call("reschedule", start=NOON_LOCAL), say("Moved.")],
        phone,
    )

    await agent.handle_turn(call_id, "Move it to noon")
    await _let_holds_lapse(app_sessions, tenant, call_id)
    await agent.handle_turn(call_id, "Yes")

    assert await _callers_bookings(app_sessions, tenant, phone) == [NOON]


async def test_a_move_whose_hold_ran_out_is_refused_if_someone_else_took_the_time(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    booked = await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions, tenant, [*OFFER_NOON, tool_call("confirm_booking"), say("Sorry.")], phone
    )

    await agent.handle_turn(call_id, "Move it to noon")
    await _let_holds_lapse(app_sessions, tenant, call_id)
    await _someone_else_books(app_sessions, tenant, booked.staff_id, NOON)
    await agent.handle_turn(call_id, "Yes")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert _code(results[-1]) == "slot_taken"
    assert await _callers_bookings(app_sessions, tenant, phone) == [TEN_AM]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (
            tool_call("reschedule", start=NOON_LOCAL),
            tool_call("hold_slot", service="Blood test", start=TWO_PM_LOCAL),
        ),
        (
            tool_call("hold_slot", service="Blood test", start=TWO_PM_LOCAL),
            tool_call("reschedule", start=NOON_LOCAL),
        ),
    ],
    ids=["move then book", "book then move"],
)
async def test_a_move_and_a_new_booking_are_dealt_with_one_at_a_time(
    first: ChatResponse, second: ChatResponse, app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """A call holds one time, so the second would silently drop the first."""
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    await _add_other_service(app_sessions, tenant, "Blood test")
    agent, _, call_id = await _call(app_sessions, tenant, [first, second, say("First one?")], phone)

    await agent.handle_turn(call_id, "Move my consultation to noon and book a blood test at 2pm")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert results[0]["ok"] is True
    assert _code(results[1]) == "one_at_a_time"
    assert await _has_live_hold(app_sessions, tenant, call_id)


async def test_agreeing_again_after_a_finished_move_does_not_book_again(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            *OFFER_NOON,
            *AGREE_TO_MOVE,
            tool_call("confirm_booking"),
            say("That's all done."),
            tool_call("confirm_booking"),
            say("Yes, all done."),
        ],
        phone,
    )

    await agent.handle_turn(call_id, "Move it to noon")
    await agent.handle_turn(call_id, "Yes please, go ahead")
    await agent.handle_turn(call_id, "Yes, that's right")
    await agent.handle_turn(call_id, "Yes, thanks")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert results[-1]["already_booked"] is True
    assert results[-1]["start"] == NOON_LOCAL
    assert "Do not book" in str(results[-1]["next"])
    assert await _callers_bookings(app_sessions, tenant, phone) == [NOON]


@pytest.mark.parametrize(
    ("move_to", "ends_at"),
    [(NOON_LOCAL, NOON), (AFTER_HOURS_LOCAL, TEN_AM)],
    ids=["the move worked", "the move failed"],
)
async def test_a_second_appointment_is_refused_once_a_move_was_tried(
    move_to: str, ends_at: datetime, app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("reschedule", start=move_to),
            say("About that move."),
            tool_call("confirm_booking"),
            say("Let me check."),
            tool_call("hold_slot", service=SERVICE, start=TWO_PM_LOCAL),
            say("Sorry."),
        ],
        phone,
    )

    # Neutral wording: only the model's attempt at reschedule can trigger the refusal here.
    await agent.handle_turn(call_id, "Noon would suit me better")
    await agent.handle_turn(call_id, "Yes, go ahead")
    await agent.handle_turn(call_id, "Yes, book it")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert _code(results[-1]) == "use_reschedule"
    assert not await _has_live_hold(app_sessions, tenant, call_id)
    assert await _callers_bookings(app_sessions, tenant, phone) == [ends_at]


async def test_asking_to_move_is_enough_even_if_the_model_never_tries(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Seen on a real model: it skipped reschedule and went straight to booking a new one."""
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("hold_slot", service=SERVICE, start=NOON_LOCAL),
            *OFFER_NOON,
            *AGREE_TO_MOVE,
        ],
        phone,
    )

    await agent.handle_turn(call_id, "Please move my appointment to noon")
    results = await _tool_results(app_sessions, tenant, call_id)
    assert _code(results[0]) == "use_reschedule"
    await agent.handle_turn(call_id, "Yes")

    assert await _callers_bookings(app_sessions, tenant, phone) == [NOON]


async def test_asking_for_another_appointment_while_moving_goes_straight_to_staff(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, llm, call_id = await _call(app_sessions, tenant, OFFER_NOON, phone)

    await agent.handle_turn(call_id, "Move it to noon")
    consulted = len(llm.requests)
    reply = await agent.handle_turn(call_id, "And book me another consultation on Friday")

    assert reply.handed_off is True
    assert reply.text == SECOND_APPOINTMENT_MESSAGE
    assert len(llm.requests) == consulted
    assert await _callers_bookings(app_sessions, tenant, phone) == [TEN_AM]
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        handoff = await session.scalar(select(Handoff).where(Handoff.call_id == call_id))
    assert handoff is not None
    assert handoff.reason is HandoffReason.CALLER_REQUEST
    assert handoff.notes == "Wants another appointment while moving one."


async def test_the_refusal_also_applies_within_a_single_turn(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("reschedule", start=AFTER_HOURS_LOCAL),
            tool_call("hold_slot", service=SERVICE, start=TWO_PM_LOCAL),
            say("Sorry."),
        ],
        phone,
    )

    await agent.handle_turn(call_id, "Noon would suit me better")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert _code(results[-1]) == "use_reschedule"


async def test_a_failed_move_can_still_finish_as_a_move(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("reschedule", start=AFTER_HOURS_LOCAL),
            say("We're closed then. Another time?"),
            tool_call("hold_slot", service=SERVICE, start=NOON_LOCAL),
            *OFFER_NOON,
            *AGREE_TO_MOVE,
        ],
        phone,
    )

    await agent.handle_turn(call_id, "Move it to 8pm")
    await agent.handle_turn(call_id, "Noon then")
    await agent.handle_turn(call_id, "Yes")

    assert await _callers_bookings(app_sessions, tenant, phone) == [NOON]


async def test_a_different_service_can_still_be_booked_after_a_move(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    await _add_other_service(app_sessions, tenant, "Blood test")
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            *OFFER_NOON,
            *AGREE_TO_MOVE,
            tool_call("hold_slot", service="Blood test", start=TWO_PM_LOCAL),
            tool_call("confirm_booking"),
            say("Booked."),
        ],
        phone,
    )

    for text in ("Move it to noon", "Yes", "Also a blood test at 2pm", "Yes"):
        await agent.handle_turn(call_id, text)

    results = await _tool_results(app_sessions, tenant, call_id)
    assert "already_booked" not in results[-1]
    assert "moved" not in results[-1]
    assert await _callers_bookings(app_sessions, tenant, phone) == [NOON, TWO_PM]


async def test_a_second_appointment_is_fine_when_nothing_is_being_moved(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("hold_slot", service=SERVICE, start=NOON_LOCAL),
            tool_call("confirm_booking"),
            say("Booked."),
        ],
        phone,
    )

    await agent.handle_turn(call_id, "I need another consultation at noon")
    await agent.handle_turn(call_id, "Yes")

    assert await _callers_bookings(app_sessions, tenant, phone) == [TEN_AM, NOON]


async def test_cancelling_and_rebooking_the_same_service_works(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            *ASK_TO_CANCEL,
            *AGREE_TO_CANCEL,
            tool_call("hold_slot", service=SERVICE, start=NOON_LOCAL),
            tool_call("confirm_booking"),
            say("Booked."),
        ],
        phone,
    )

    for text in ("Cancel it", "Yes", "Actually book noon instead", "Yes"):
        await agent.handle_turn(call_id, text)

    assert await _callers_bookings(app_sessions, tenant, phone) == [NOON]


# --- A cancellation needs the caller's agreement ------------------------------------


async def test_a_cancellation_cannot_be_agreed_in_the_same_turn(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [tool_call("cancel_booking"), tool_call("confirm_booking"), say("Well?")],
        phone,
    )

    await agent.handle_turn(call_id, "Cancel it")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert _code(results[-1]) == "confirmation_required"
    assert await _callers_bookings(app_sessions, tenant, phone) == [TEN_AM]


async def test_a_caller_who_says_no_to_cancelling_keeps_their_booking(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions, tenant, [*ASK_TO_CANCEL, say("No problem, it stays.")], phone
    )

    await agent.handle_turn(call_id, "Cancel it")
    await agent.handle_turn(call_id, "No, keep it")
    await agent.end_call(call_id)

    assert await _callers_bookings(app_sessions, tenant, phone) == [TEN_AM]


async def test_saying_it_is_cancelled_before_the_caller_agreed_is_a_false_claim(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("cancel_booking"),
            say("Your appointment has been cancelled."),
            say("Shall I cancel it?"),
        ],
        phone,
    )

    reply = await agent.handle_turn(call_id, "Cancel it")

    assert reply.text == "Shall I cancel it?"


async def test_repeating_the_cancellation_on_a_later_turn_finishes_it(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [*ASK_TO_CANCEL, tool_call("cancel_booking"), say("Cancelled.")],
        phone,
    )

    await agent.handle_turn(call_id, "Cancel it")
    await agent.handle_turn(call_id, "Yes")

    assert await _callers_bookings(app_sessions, tenant, phone) == []


async def test_repeating_the_cancellation_in_the_same_turn_does_not_finish_it(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions, tenant, [tool_call("cancel_booking"), *ASK_TO_CANCEL], phone
    )

    await agent.handle_turn(call_id, "Cancel it")

    assert await _callers_bookings(app_sessions, tenant, phone) == [TEN_AM]


async def test_yes_to_cancelling_one_booking_does_not_cancel_another(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    first = await _existing_booking(app_sessions, tenant, phone)
    second = await _existing_booking(app_sessions, tenant, phone, TEN_AM + timedelta(days=1))
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("cancel_booking", booking=booking_ref(first.id)),
            say("Cancel the first?"),
            tool_call("cancel_booking", booking=booking_ref(second.id)),
            say("Cancel the second?"),
            *AGREE_TO_CANCEL,
        ],
        phone,
    )

    await agent.handle_turn(call_id, "Cancel my first one")
    await agent.handle_turn(call_id, "Sorry, I meant the second")
    assert await _callers_bookings(app_sessions, tenant, phone) == [first.start, second.start]
    await agent.handle_turn(call_id, "Yes")

    assert await _callers_bookings(app_sessions, tenant, phone) == [first.start]


async def test_agreeing_again_after_a_cancellation_says_it_is_done(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            *ASK_TO_CANCEL,
            *AGREE_TO_CANCEL,
            tool_call("confirm_booking"),
            say("All done."),
            tool_call("confirm_booking"),
            say("Yes, all done."),
        ],
        phone,
    )

    await agent.handle_turn(call_id, "Cancel it")
    await agent.handle_turn(call_id, "Yes")
    await agent.handle_turn(call_id, "Yes, thanks")
    await agent.handle_turn(call_id, "Yes, thank you")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert results[-1]["already_cancelled"] is True
    assert "cancelled" in str(results[-1]["next"])


async def test_asking_to_cancel_drops_a_time_offered_earlier(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions, tenant, [*OFFER_NOON, *ASK_TO_CANCEL, *AGREE_TO_CANCEL], phone
    )

    await agent.handle_turn(call_id, "Move it to noon")
    await agent.handle_turn(call_id, "Actually just cancel it")
    assert not await _has_live_hold(app_sessions, tenant, call_id)
    await agent.handle_turn(call_id, "Yes")

    assert await _callers_bookings(app_sessions, tenant, phone) == []


async def test_a_new_offer_replaces_the_question_about_cancelling(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """The yes belongs to the latest question, so the earlier booking must not be cancelled."""
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    await _add_other_service(app_sessions, tenant, "Blood test")
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            *ASK_TO_CANCEL,
            tool_call("hold_slot", service="Blood test", start=TWO_PM_LOCAL),
            tool_call("confirm_booking"),
            say("Booked."),
        ],
        phone,
    )

    await agent.handle_turn(call_id, "Cancel it")
    await agent.handle_turn(call_id, "No, book me a blood test at 2pm")
    await agent.handle_turn(call_id, "Yes")

    assert await _callers_bookings(app_sessions, tenant, phone) == [TEN_AM, TWO_PM]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (
            tool_call("cancel_booking"),
            tool_call("hold_slot", service="Blood test", start=TWO_PM_LOCAL),
        ),
        (
            tool_call("hold_slot", service="Blood test", start=TWO_PM_LOCAL),
            tool_call("cancel_booking"),
        ),
    ],
    ids=["cancel then book", "book then cancel"],
)
async def test_a_cancellation_and_a_new_booking_are_dealt_with_one_at_a_time(
    first: ChatResponse, second: ChatResponse, app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    await _add_other_service(app_sessions, tenant, "Blood test")
    agent, _, call_id = await _call(app_sessions, tenant, [first, second, say("First one?")], phone)

    await agent.handle_turn(call_id, "Cancel that and book a blood test at 2pm")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert results[0]["ok"] is True
    assert _code(results[1]) == "one_at_a_time"


# --- Knowing a returning caller -----------------------------------------------------


async def _name_customer(sessions: Sessions, tenant: SeededTenant, phone: str, name: str) -> None:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        customer = await session.scalar(select(Customer).where(Customer.phone_e164 == phone))
        assert customer is not None
        customer.name = name


async def test_a_new_caller_gets_the_plain_greeting_and_is_a_new_patient_to_the_model(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, llm, call_id = await _call(app_sessions, tenant, [say("Which service?")], name=None)

    greeting = await agent.greet(call_id)
    await agent.handle_turn(call_id, "I'd like to book")

    assert greeting.startswith("Hello, you've reached")
    assert "name unknown, new patient" in llm.requests[0][0].content


async def test_a_returning_caller_is_welcomed_back_by_name(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    await _name_customer(app_sessions, tenant, phone, "Ravi")
    after_the_visit = TEN_AM + timedelta(days=1)
    llm = ScriptedLLM([say("Hi Ravi.")])
    agent = AgentService(app_sessions, llm, tenant.tenant_id, now=lambda: after_the_visit)
    call = await agent.start_call(phone)

    greeting = await agent.greet(call.id)
    await agent.handle_turn(call.id, "I'd like to book again")

    assert greeting.startswith("Hello Ravi, welcome back to")
    assert "Caller: Ravi, returning patient, 1 past visit." in llm.requests[0][0].content


async def test_a_known_name_without_a_visit_yet_is_not_welcomed_back(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Their only booking is still to come, so they have not been in yet."""
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    await _name_customer(app_sessions, tenant, phone, "Meera")
    agent, _, call_id = await _call(app_sessions, tenant, [], phone, name=None)

    assert (await agent.greet(call_id)).startswith("Hello Meera, you've reached")


# --- A caller who only says hello -----------------------------------------------------


async def test_a_first_hello_is_greeted_with_the_services_without_the_model(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """A model once answered "Hello." by looking up times for a service nobody had named."""
    agent, llm, call_id = await _call(app_sessions, tenant, [])

    reply = await agent.handle_turn(call_id, "Hello.")

    assert reply.text.startswith("Hello, welcome to Clinic ")
    assert "! We offer " in reply.text
    assert "Consultation" in reply.text
    assert reply.text.endswith("How can I help you today?")
    assert llm.requests == []
    assert await _tool_results(app_sessions, tenant, call_id) == []


async def test_a_hello_that_asks_for_something_goes_to_the_model(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(app_sessions, tenant, [say("Which day?")])

    reply = await agent.handle_turn(call_id, "Hello, I need a consultation")

    assert reply.text == "Which day?"


async def test_uh_after_the_greeting_asks_again_with_the_services(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """From a live call: "Uh..." got "Which day would you like?" for a booking nobody asked for."""
    agent, llm, call_id = await _call(app_sessions, tenant, [])

    await agent.handle_turn(call_id, "Hello")
    reply = await agent.handle_turn(call_id, "Uh...")

    assert reply.text.startswith("Sorry, I didn't catch that. We offer ")
    assert reply.text.endswith("Which one would you like to book?")
    assert llm.requests == []


async def test_uh_in_the_middle_of_booking_repeats_the_last_question(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, llm, call_id = await _call(app_sessions, tenant, [say("Which day would you like?")])

    await agent.handle_turn(call_id, "I want a consultation")
    reply = await agent.handle_turn(call_id, "Um.")
    again = await agent.handle_turn(call_id, "Hmm")

    assert reply.text == "Sorry, I didn't catch that. Which day would you like?"
    assert again.text == reply.text
    assert len(llm.requests) == 1


async def test_three_sounds_in_a_row_with_no_words_hand_off(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(app_sessions, tenant, [])

    replies = [await agent.handle_turn(call_id, text) for text in ("Uh", "Um", "Hmm")]

    assert [reply.handed_off for reply in replies] == [False, False, True]
    reason = await _handoff_reason(app_sessions, tenant, call_id)
    assert reason is HandoffReason.REPEATED_MISUNDERSTANDING


async def test_a_sentence_cut_off_in_the_middle_is_asked_again(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """From a live call: "I would like to" got a blood test on Monday nobody had asked for."""
    agent, llm, call_id = await _call(app_sessions, tenant, [])

    reply = await agent.handle_turn(call_id, "I would like to")

    assert reply.text.startswith("Sorry, I didn't catch that. We offer ")
    assert llm.requests == []


# --- What the caller said, when the model leaves it out --------------------------------


async def test_a_time_the_caller_named_is_checked_even_if_the_model_leaves_it_out(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """From a live call: "12 PM." got three times to choose from instead of 12 PM."""
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10]), say("OK.")],
    )

    await agent.handle_turn(call_id, "Monday at 10 please")

    (result,) = await _tool_results(app_sessions, tenant, call_id)
    assert result["requested_time_free"] is True
    assert "hold_slot" in str(result["next"])


async def test_looking_up_a_different_weekday_from_the_one_said_is_refused(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """From live calls: "Thursday" was looked up as Saturday, and when Thursday was full,
    Friday was offered instead without a word. Every look-up must be the day asked for."""
    tuesday = (TEN_AM + timedelta(days=1)).date().isoformat()
    monday = TEN_AM.date().isoformat()
    monday_after = (TEN_AM + timedelta(days=7)).date().isoformat()
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("check_availability", service=SERVICE, date=tuesday),
            tool_call("check_availability", service=SERVICE, date=monday),
            tool_call("check_availability", service=SERVICE, date=tuesday),
            tool_call("check_availability", service=SERVICE, date=monday_after),
            say("Monday is free."),
        ],
    )

    await agent.handle_turn(call_id, "Is Monday free?")

    moved, right, other_day, next_monday = await _tool_results(app_sessions, tenant, call_id)
    # The first look-up of the turn is moved to the Monday said; a later one is refused.
    assert moved["ok"] is True
    assert moved["date"] == coming(0, datetime.now(UTC).date()).isoformat()
    assert right["ok"] is True
    assert _code(other_day) == "wrong_weekday"
    assert "Monday" in str(other_day["error"])
    assert next_monday["ok"] is True


# Thursday 3 January 2030, like the user's call on Thursday 31 December. The tenant is on UTC.
THURSDAY_3_JANUARY = datetime(2030, 1, 3, 8, 0, tzinfo=UTC)


async def _call_on(
    sessions: Sessions, tenant: SeededTenant, script: Sequence[ChatResponse | LLMError]
) -> tuple[AgentService, uuid.UUID]:
    llm = ScriptedLLM(script)
    agent = AgentService(sessions, llm, tenant.tenant_id, now=lambda: THURSDAY_3_JANUARY)
    call = await agent.start_call(random_e164())
    return agent, call.id


@pytest.mark.parametrize(
    ("said", "models_date", "meant"),
    [
        # From the user's call: the model looked up a Monday for "next Friday"...
        ("Can I book for next Friday?", "2030-01-14", "2030-01-11"),
        # ...and a Tuesday for this.
        ("Not Monday, next Thursday.", "2030-01-08", "2030-01-10"),
        ("Tomorrow please", "2030-01-05", "2030-01-04"),
    ],
)
async def test_the_day_looked_up_is_the_one_the_caller_meant(
    app_sessions: Sessions, tenant: SeededTenant, said: str, models_date: str, meant: str
) -> None:
    agent, call_id = await _call_on(
        app_sessions,
        tenant,
        [tool_call("check_availability", service=SERVICE, date=models_date), say("OK.")],
    )

    await agent.handle_turn(call_id, f"I'd like a consultation. {said}")

    [result] = await _tool_results(app_sessions, tenant, call_id)
    assert result["ok"] is True
    assert result["date"] == meant


async def test_a_doctor_away_is_told_before_any_other_day_is_looked_up(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """From the user's call: told the doctor was away today, the model looked up Monday at
    once and asked what time on Monday, so the caller never heard she was away."""
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        staff_id = await session.scalar(
            select(StaffService.staff_id).where(StaffService.service_id == tenant.service_id)
        )
        assert staff_id is not None
        session.add(
            TimeOff(
                tenant_id=tenant.tenant_id,
                staff_id=staff_id,
                during=Range(
                    THURSDAY_3_JANUARY.replace(hour=0),
                    THURSDAY_3_JANUARY.replace(hour=0) + timedelta(days=2),
                    bounds="[)",
                ),
            )
        )
    agent, call_id = await _call_on(
        app_sessions,
        tenant,
        [
            tool_call("check_availability", service=SERVICE, date="2030-01-03"),
            tool_call("check_availability", service=SERVICE, date="2030-01-07"),
            say("Staff 0 is away today."),
        ],
    )

    await agent.handle_turn(call_id, "Can I see the doctor today?")

    away, jumped = await _tool_results(app_sessions, tenant, call_id)
    assert away["staff_away"] == "Staff 0"
    assert away["back_on"] == "2030-01-05"
    assert "ask if Saturday the 5th suits them" in str(away["next"])
    assert _code(jumped) == "tell_the_caller_first"
    assert "away on Thursday the 3rd and back on Saturday the 5th" in str(jumped["error"])


async def test_an_unreadable_tool_call_is_asked_for_once_more(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """From the user's call: one unreadable tool call from Groq passed the caller to staff."""
    agent, call_id = await _call_on(
        app_sessions,
        tenant,
        [LLMBadToolCallError("The model produced an invalid tool call."), say("Which day?")],
    )
    twice, twice_id = await _call_on(
        app_sessions,
        tenant,
        [LLMBadToolCallError("bad"), LLMBadToolCallError("bad again")],
    )

    reply = await agent.handle_turn(call_id, "I'd like a consultation")
    gave_up = await twice.handle_turn(twice_id, "I'd like a consultation")

    assert reply.text == "Which day?"
    assert reply.handed_off is False
    errors = [
        e.payload["kind"]
        for e in await _events(app_sessions, tenant, call_id)
        if e.type is CallEventType.ERROR
    ]
    assert errors == ["bad_tool_call"]
    assert gave_up.handed_off is True


async def test_a_full_day_says_to_tell_the_caller_and_try_the_same_day_next_week(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """From a live call: Thursday evening had nothing left, and Friday was offered instead."""
    gone = (TEN_AM - timedelta(days=14)).date()  # a Monday already over: nothing is free
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [tool_call("check_availability", service=SERVICE, date=gone.isoformat()), say("OK.")],
    )

    await agent.handle_turn(call_id, "Monday please")

    (result,) = await _tool_results(app_sessions, tenant, call_id)
    assert result["times"] == []
    week_after = (gone + timedelta(days=7)).isoformat()
    assert f"{spoken_day(gone)} has no free times" in str(result["next"])
    assert f"Monday {week_after}" in str(result["next"])


async def test_a_question_said_twice_is_said_once(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [say("Great choice. Which day would suit you?Which day would suit you?")],
    )

    reply = await agent.handle_turn(call_id, "Physiotherapy")

    assert reply.text == "Great choice. Which day would suit you?"


async def test_the_model_cannot_say_the_caller_asked_for_a_person_when_they_did_not(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """From a live call: a caller who said "12 p.m." was passed to staff "at their request"."""
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [tool_call("handoff_to_human", reason="caller_request"), say("12 PM it is.")],
    )

    reply = await agent.handle_turn(call_id, "12 p.m.")

    assert reply.text == "12 PM it is."
    assert not reply.handed_off
    (result,) = await _tool_results(app_sessions, tenant, call_id)
    assert _code(result) == "not_asked_for_a_person"
    assert await _handoff_reason(app_sessions, tenant, call_id) is None


async def test_a_placeholder_name_is_not_saved_or_greeted(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """From a live call: a model saved a caller as "Unknown", then greeted them by it."""
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    await _name_customer(app_sessions, tenant, phone, "Unknown")
    agent, llm, call_id = await _call(
        app_sessions, tenant, [say("Which service?")], phone, name=None
    )

    greeting = await agent.greet(call_id)
    await agent.handle_turn(call_id, "I want to book")

    assert greeting.startswith("Hello, you've reached")
    assert "Caller: name unknown," in llm.requests[0][0].content


async def test_times_are_not_looked_up_until_the_caller_says_a_day(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """From a live call: "Physiotherapy" got Friday's times, a day the caller never chose."""
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10]),
            tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10]),
        ],
    )

    asked = await agent.handle_turn(call_id, "A consultation please")
    await agent.handle_turn(call_id, "Monday")

    assert asked.text == "Which day would suit you?"

    refused, looked_up = await _tool_results(app_sessions, tenant, call_id)
    assert _code(refused) == "ask_the_day"
    assert looked_up["ok"] is True


async def test_okay_before_choosing_a_service_asks_which_service(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """From a live call: "Okay." after the greeting got "Which day would you like?"."""
    agent, llm, call_id = await _call(app_sessions, tenant, [])

    await agent.handle_turn(call_id, "Hello")
    reply = await agent.handle_turn(call_id, "Okay.")

    assert reply.text.startswith("Sorry, I didn't catch which service you'd like. We offer ")
    assert reply.text.endswith("Which one would you like to book?")
    assert llm.requests == []


async def test_okay_later_in_a_call_goes_to_the_model(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Once something has been asked for, "okay" usually answers the agent's question."""
    agent, llm, call_id = await _call(
        app_sessions, tenant, [say("Which day?"), say("Great, which day?")]
    )

    await agent.handle_turn(call_id, "A consultation please")
    reply = await agent.handle_turn(call_id, "Okay")

    assert reply.text == "Great, which day?"
    assert len(llm.requests) == 2


async def test_saying_only_okay_three_times_hands_off(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(app_sessions, tenant, [])

    replies = [await agent.handle_turn(call_id, text) for text in ("Okay", "Yes", "Uh")]

    assert [reply.handed_off for reply in replies] == [False, False, True]


async def test_hello_later_in_a_call_goes_to_the_model(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Mid-call, "Hello?" usually means "are you still there?", not a new start."""
    agent, _, call_id = await _call(
        app_sessions, tenant, [say("Which day?"), say("Yes, I'm here. Which day?")]
    )

    await agent.handle_turn(call_id, "I need a consultation")
    reply = await agent.handle_turn(call_id, "Hello?")

    assert reply.text == "Yes, I'm here. Which day?"


async def test_an_empty_reply_is_asked_for_again_before_handing_off(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(app_sessions, tenant, [say(""), say("Which day?")])

    reply = await agent.handle_turn(call_id, "I need a consultation")

    assert reply.text == "Which day?"
    assert not reply.handed_off


async def test_two_empty_replies_hand_off(app_sessions: Sessions, tenant: SeededTenant) -> None:
    agent, _, call_id = await _call(app_sessions, tenant, [say(""), say("")])

    reply = await agent.handle_turn(call_id, "I need a consultation")

    assert reply.handed_off
    assert await _handoff_reason(app_sessions, tenant, call_id) is HandoffReason.LOW_CONFIDENCE


# --- The caller chooses the time ----------------------------------------------------


async def test_a_time_the_caller_never_heard_cannot_be_held(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """From a live call: the caller named only the service, and the model held a time itself."""
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [tool_call("hold_slot", service=SERVICE, start=TEN_LOCAL), say("Which day suits you?")],
    )

    await agent.handle_turn(call_id, "I want to book a consultation")

    (result,) = await _tool_results(app_sessions, tenant, call_id)
    assert _code(result) == "caller_has_not_chosen"
    assert not await _has_live_hold(app_sessions, tenant, call_id)


async def test_a_time_the_agent_offered_can_be_held_once_the_caller_picks_it(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10]),
            say("On Monday I have 10 AM, 11 AM or 2 PM. Which suits you?"),
            *HELD_AND_ASK,
            tool_call("confirm_booking"),
            say("You're booked."),
        ],
    )

    await agent.handle_turn(call_id, "What is free on Monday for a consultation?")
    await agent.handle_turn(call_id, "The first one")
    assert await _bookings_on_call(app_sessions, tenant, call_id) == 0
    await agent.handle_turn(call_id, "Yes")

    assert await _bookings_on_call(app_sessions, tenant, call_id) == 1


async def test_free_times_tell_the_model_to_let_the_caller_choose(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10]), say("OK.")],
    )

    await agent.handle_turn(call_id, "What's free on Monday for a consultation?")

    (result,) = await _tool_results(app_sessions, tenant, call_id)
    assert result["times"]
    assert "choose" in str(result["next"])


async def test_after_the_day_the_caller_is_asked_what_time_before_any_is_offered(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """From a live call: "Thursday" was answered with three times of the model's choosing."""
    look_up = tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10])
    agent, _, call_id = await _call(
        app_sessions, tenant, [look_up, look_up, say("What time?"), look_up, say("10 or 11?")]
    )

    await agent.handle_turn(call_id, "Can I have a consultation on Monday?")
    await agent.handle_turn(call_id, "Monday")

    first, repeated, next_turn = await _tool_results(app_sessions, tenant, call_id)
    for result in (first, repeated):
        assert result["ask_time"] is True
        assert "what time suits them" in str(result["next"])
        assert "times" not in result
    assert next_turn["times"]  # asked once already, so a caller with no answer hears some


async def test_afternoon_offers_afternoon_times_and_holds_none(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """From a live call: "Afternoon." was held at 1 PM. "Which one" had been read as 1 o'clock."""
    one_pm = (TEN_AM + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M")
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            say("Morning or afternoon? Which one works best for you?"),
            tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10], time="13:00"),
            tool_call("hold_slot", service=SERVICE, start=one_pm),
            say("I have 1 PM or 3 PM."),
        ],
    )

    await agent.handle_turn(call_id, "A consultation on Monday")
    await agent.handle_turn(call_id, "Afternoon.")

    offered, held = await _tool_results(app_sessions, tenant, call_id)
    times = offered["times"]
    assert isinstance(times, list)
    assert times
    assert all("12:00" <= start < "17:00" for start in times)
    assert _code(held) == "caller_has_not_chosen"
    assert not await _has_live_hold(app_sessions, tenant, call_id)


async def _book_everyone_at_ten(sessions: Sessions, tenant: SeededTenant) -> None:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        scheduling = SchedulingService(session, tenant.tenant_id)
        found = await scheduling.availability(tenant.service_id, TEN_AM.date())
    for slot in found.slots:
        if slot.start == TEN_AM:
            await _someone_else_books(sessions, tenant, slot.staff_id, TEN_AM)


async def test_a_booked_time_is_said_to_be_booked_with_the_rest_of_the_day(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    await _book_everyone_at_ten(app_sessions, tenant)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10]),
            tool_call("hold_slot", service=SERVICE, start=TEN_LOCAL),
            say("10 AM is booked."),
        ],
    )

    await agent.handle_turn(call_id, "A consultation on Monday at 10 please")

    looked_up, held = await _tool_results(app_sessions, tenant, call_id)
    assert looked_up["requested_time_free"] is False
    assert looked_up["already_booked"] is True
    assert "Tell the caller 10 AM is already booked." in str(looked_up["next"])
    assert "ask which time suits them" in str(looked_up["next"])
    assert looked_up["free_times"] == ["9 AM to 9:30 AM", "10:30 AM to 4:30 PM"]
    assert _code(held) == "slot_taken"
    assert "already booked" in str(held["error"])


async def test_a_time_when_the_clinic_is_closed_is_not_called_booked(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10]), say("Sorry.")],
    )

    await agent.handle_turn(call_id, "A consultation on Monday at 8 pm")

    (result,) = await _tool_results(app_sessions, tenant, call_id)
    assert result["requested_time_free"] is False
    assert "already_booked" not in result
    assert "8 PM is not available that day" in str(result["next"])
    assert result["free_times"]


async def test_the_callers_own_held_time_is_not_called_booked(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """10:15 overlaps the 10:00 this call is holding, but nobody else has it."""
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            *HELD_AND_ASK,
            tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10]),
            say("10:15 is free."),
        ],
    )

    await agent.handle_turn(call_id, "A consultation on Monday at 10 please")
    await agent.handle_turn(call_id, "Make it 10:15")

    result = (await _tool_results(app_sessions, tenant, call_id))[-1]
    assert result["requested_time_free"] is True


async def test_a_move_uses_the_time_the_model_worked_out(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10], time="20:00"),
            say("OK."),
        ],
    )

    await agent.handle_turn(call_id, "Move my 10 o'clock to ten hours later")

    (result,) = await _tool_results(app_sessions, tenant, call_id)
    assert "8 PM is not available" in str(result["next"])


# --- Telling the model the truth about what can be confirmed ------------------------


async def test_confirming_with_nothing_held_says_to_hold_first(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """A small model said "I can hold that" without doing it, then looped on this error."""
    agent, _, call_id = await _call(
        app_sessions, tenant, [tool_call("confirm_booking"), say("One moment.")]
    )

    await agent.handle_turn(call_id, "Yes please")

    [result] = await _tool_results(app_sessions, tenant, call_id)
    assert _code(result) == "nothing_held"
    assert "hold_slot" in str(result["error"])


@pytest.mark.parametrize(
    "failed_step",
    [
        tool_call("reschedule", start=AFTER_HOURS_LOCAL),
        tool_call("hold_slot", service=SERVICE, start=AFTER_HOURS_LOCAL),
    ],
    ids=["reschedule", "hold_slot"],
)
async def test_a_step_that_failed_leaves_nothing_to_confirm(
    failed_step: ChatResponse, app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Neither a failed move nor a failed hold can be mistaken for something to confirm."""
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions, tenant, [failed_step, tool_call("confirm_booking"), say("Sorry.")], phone
    )

    await agent.handle_turn(call_id, "Book or move something")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert _code(results[-1]) == "nothing_held"
    assert await _callers_bookings(app_sessions, tenant, phone) == [TEN_AM]


async def test_a_booking_still_happens_if_its_hold_ran_out_and_the_time_is_free(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Found on the live stack: the model took so long that every hold lapsed before the yes."""
    agent, _, call_id = await _call(
        app_sessions, tenant, [*HELD_AND_ASK, tool_call("confirm_booking"), say("Booked.")]
    )

    await agent.handle_turn(call_id, "10 please")
    await _let_holds_lapse(app_sessions, tenant, call_id)
    await agent.handle_turn(call_id, "Yes")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert results[-1]["ok"] is True
    assert results[-1]["start"] == TEN_LOCAL
    assert await _bookings_on_call(app_sessions, tenant, call_id) == 1
    assert not await _has_live_hold(app_sessions, tenant, call_id)


async def test_a_booking_whose_hold_ran_out_is_refused_if_someone_else_took_the_time(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    staff_id = await add_bookable_staff(app_sessions, tenant)
    name = await _staff_name(app_sessions, tenant, staff_id)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("hold_slot", service=SERVICE, start=TEN_LOCAL, staff=name),
            tool_call("confirm_booking"),
            say("Sorry."),
        ],
    )

    await agent.handle_turn(call_id, f"10 please, with {name}")
    await _let_holds_lapse(app_sessions, tenant, call_id)
    await _someone_else_books(app_sessions, tenant, staff_id, TEN_AM)
    await agent.handle_turn(call_id, "Yes")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert _code(results[-1]) == "slot_taken"
    assert await _bookings_on_call(app_sessions, tenant, call_id) == 0


async def test_a_later_offer_can_be_confirmed_after_an_earlier_booking_on_the_call(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """The second yes is about the second offer, not the appointment already made."""
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            *HELD_AND_ASK,
            tool_call("confirm_booking"),
            tool_call("hold_slot", service=SERVICE, start=NOON_LOCAL),
            tool_call("confirm_booking"),
        ],
    )

    for text in ("10 please", "Yes", "And noon too"):
        await agent.handle_turn(call_id, text)
    await _let_holds_lapse(app_sessions, tenant, call_id)
    await agent.handle_turn(call_id, "Yes")

    assert await _bookings_on_call(app_sessions, tenant, call_id) == 2


async def test_a_lapsed_hold_finds_the_right_person_when_two_share_a_name(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Both are called "Staff 0", and only one of them offers the blood test."""
    await add_bookable_staff(app_sessions, tenant)
    await _add_other_service(app_sessions, tenant, "Blood test")
    await add_bookable_staff(app_sessions, tenant)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("hold_slot", service="Blood test", start=TWO_PM_LOCAL),
            tool_call("confirm_booking"),
            say("Booked."),
        ],
    )

    await agent.handle_turn(call_id, "A blood test at 2pm")
    await _let_holds_lapse(app_sessions, tenant, call_id)
    await agent.handle_turn(call_id, "Yes")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert results[-1]["service"] == "Blood test"
    assert await _bookings_on_call(app_sessions, tenant, call_id) == 1


async def test_a_lapsed_hold_is_taken_again_for_the_service_that_was_offered(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """A failed attempt in between must not change what the caller's yes refers to."""
    await _add_other_service(app_sessions, tenant, "Blood test")
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("hold_slot", service="Blood test", start=TWO_PM_LOCAL),
            tool_call("hold_slot", service=SERVICE, start=AFTER_HOURS_LOCAL),
            tool_call("confirm_booking"),
            say("Booked."),
        ],
    )

    await agent.handle_turn(call_id, "A blood test at 2pm")
    await agent.handle_turn(call_id, "Could I have a consultation at 8pm?")
    await _let_holds_lapse(app_sessions, tenant, call_id)
    await agent.handle_turn(call_id, "Just the blood test then, yes")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert results[-1]["service"] == "Blood test"
    assert results[-1]["start"] == TWO_PM_LOCAL


async def test_a_lapsed_hold_after_a_move_books_what_was_offered_not_the_move(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    await _existing_booking(app_sessions, tenant, phone)
    await _add_other_service(app_sessions, tenant, "Blood test")
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            *OFFER_NOON,
            *AGREE_TO_MOVE,
            tool_call("hold_slot", service="Blood test", start=TWO_PM_LOCAL),
            tool_call("confirm_booking"),
            say("Booked."),
        ],
        phone,
    )

    await agent.handle_turn(call_id, "Move it to noon")
    await agent.handle_turn(call_id, "Yes")
    await agent.handle_turn(call_id, "And a blood test at 2pm")
    await _let_holds_lapse(app_sessions, tenant, call_id)
    await agent.handle_turn(call_id, "Yes")

    results = await _tool_results(app_sessions, tenant, call_id)
    assert "already_booked" not in results[-1]
    assert await _callers_bookings(app_sessions, tenant, phone) == [NOON, TWO_PM]


async def test_availability_reaches_the_afternoon(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Only the morning was listed, so "Wednesday afternoon" was offered 10:00."""
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10]), say("OK.")],
    )

    await agent.handle_turn(call_id, "Any time in the afternoon?")

    [result] = await _tool_results(app_sessions, tenant, call_id)
    times = result["times"]
    assert isinstance(times, list)
    assert {"12:00", "15:00", "16:30"} <= set(times)
    assert "11:30" not in times


async def test_a_doctor_on_leave_is_said_to_be_away_with_the_day_they_are_back(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    midnight = TEN_AM.replace(hour=0)
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        staff_id = await session.scalar(
            select(StaffService.staff_id).where(StaffService.service_id == tenant.service_id)
        )
        assert staff_id is not None
        session.add(
            TimeOff(
                tenant_id=tenant.tenant_id,
                staff_id=staff_id,
                during=Range(midnight, midnight + timedelta(days=2), bounds="[)"),
                reason="Family wedding",
            )
        )
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10]), say("OK.")],
    )

    await agent.handle_turn(call_id, "Can I come in on Monday at 10?")

    [result] = await _tool_results(app_sessions, tenant, call_id)
    wednesday = (TEN_AM + timedelta(days=2)).date()
    assert result["staff_away"] == "Staff 0"
    assert result["back_on"] == wednesday.isoformat()
    assert f"Staff 0 is away on {spoken_day(TEN_AM.date())}." in str(result["next"])
    assert f"back on {spoken_day(wednesday)}" in str(result["next"])
    assert "Family wedding" not in str(result)


async def test_availability_uses_the_clinics_own_half_hours(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Nepal is 5:45 ahead of UTC, so half hours counted in UTC would hide 10:00 local."""
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        clinic = await session.get(Tenant, tenant.tenant_id)
        assert clinic is not None
        clinic.timezone = "Asia/Kathmandu"
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10]), say("OK.")],
    )

    await agent.handle_turn(call_id, "What's free?")

    [result] = await _tool_results(app_sessions, tenant, call_id)
    times = result["times"]
    assert isinstance(times, list)
    assert {"09:00", "10:00", "11:00", "15:00"} <= set(times)


async def test_a_free_time_tells_the_model_to_hold_it_first(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10], time="10:00"),
            say("OK."),
            tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10], time="03:00"),
            say("OK."),
        ],
    )

    await agent.handle_turn(call_id, "Monday at 10 please")
    await agent.handle_turn(call_id, "Or 3 am?")

    free, not_free = await _tool_results(app_sessions, tenant, call_id)
    assert "hold_slot" in str(free["next"])
    assert "3 AM is not available" in str(not_free["next"])
    assert "until they pick one" in str(not_free["next"])


async def test_one_repeated_reply_reaches_the_caller_and_a_third_hands_off(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    same = say("Which day would you like?")
    agent, _, call_id = await _call(app_sessions, tenant, [same, same, same])

    first = await agent.handle_turn(call_id, "Hello, can you help me?")
    second = await agent.handle_turn(call_id, "Sorry?")
    third = await agent.handle_turn(call_id, "Hello?")

    assert (first.handed_off, second.handed_off, third.handed_off) == (False, False, True)
    assert second.text == "Which day would you like?"
    reason = await _handoff_reason(app_sessions, tenant, call_id)
    assert reason is HandoffReason.REPEATED_MISUNDERSTANDING


# --- Handoffs -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("I have crushing chest pain", HandoffReason.URGENT),
        ("What should I take for a headache?", HandoffReason.MEDICAL),
        ("I want to speak to a real person", HandoffReason.CALLER_REQUEST),
    ],
)
async def test_policy_handoffs_never_reach_the_model(
    text: str, reason: HandoffReason, app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, llm, call_id = await _call(app_sessions, tenant, [say("This must not be said.")])

    reply = await agent.handle_turn(call_id, text)

    assert reply.handed_off is True
    assert llm.requests == []
    assert await _handoff_reason(app_sessions, tenant, call_id) is reason


async def test_medical_advice_from_the_model_never_reaches_the_caller(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(
        app_sessions, tenant, [say("You should take 400 mg of ibuprofen.")]
    )

    reply = await agent.handle_turn(call_id, "My head hurts")

    assert "ibuprofen" not in reply.text
    assert reply.handed_off is True
    assert await _handoff_reason(app_sessions, tenant, call_id) is HandoffReason.MEDICAL
    events = await _events(app_sessions, tenant, call_id)
    blocked = [e for e in events if e.type is CallEventType.ERROR]
    assert blocked[0].payload["detail"] == "You should take 400 mg of ibuprofen."


async def test_a_model_failure_hands_off_rather_than_dropping_the_caller(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(app_sessions, tenant, [LLMError("connection refused")])

    reply = await agent.handle_turn(call_id, "Hello, I want to book")

    assert reply.handed_off is True
    assert await _handoff_reason(app_sessions, tenant, call_id) is HandoffReason.LOW_CONFIDENCE


async def test_a_model_stuck_in_a_loop_hands_off(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    looping = tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10])
    agent, llm, call_id = await _call(app_sessions, tenant, [looping] * 20)

    reply = await agent.handle_turn(call_id, "Hello, can I book?")

    assert reply.handed_off is True
    assert len(llm.requests) == MAX_MODEL_STEPS_PER_TURN
    assert await _handoff_reason(app_sessions, tenant, call_id) is HandoffReason.LOW_CONFIDENCE


async def test_repeated_bad_tool_calls_hand_off(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(app_sessions, tenant, [tool_call("hold_slot")] * 5)

    reply = await agent.handle_turn(call_id, "Book it")

    assert reply.handed_off is True
    assert await _handoff_reason(app_sessions, tenant, call_id) is HandoffReason.LOW_CONFIDENCE


async def test_the_model_can_hand_off_when_it_chooses(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(
        app_sessions, tenant, [tool_call("handoff_to_human", reason="low_confidence")]
    )

    reply = await agent.handle_turn(call_id, "It's complicated")

    assert reply.handed_off is True
    assert reply.text == LOW_CONFIDENCE_MESSAGE


async def test_a_wrong_weekday_never_reaches_the_caller(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Seen on a real model: "Friday the 8th" for a Sunday. The tenant is on UTC."""
    monday_7_january = datetime(2030, 1, 7, 9, 0, tzinfo=UTC)
    llm = ScriptedLLM([say("See you Friday the 8th.")])
    agent = AgentService(app_sessions, llm, tenant.tenant_id, now=lambda: monday_7_january)
    call = await agent.start_call(random_e164())

    reply = await agent.handle_turn(call.id, "When is it?")

    assert reply.text == "See you Tuesday the 8th."


async def test_a_handoff_the_caller_asked_for_says_so(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(
        app_sessions, tenant, [tool_call("handoff_to_human", reason="caller_request")]
    )

    reply = await agent.handle_turn(call_id, "Put me through to Priya")

    assert reply.text == HUMAN_MESSAGE


async def test_after_a_handoff_the_model_is_not_consulted_again(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, llm, call_id = await _call(app_sessions, tenant, [])

    await agent.handle_turn(call_id, "I want to speak to a real person")
    second = await agent.handle_turn(call_id, "Hello? Anyone there?")

    assert second.handed_off is True
    assert llm.requests == []


async def test_an_ended_call_takes_no_more_messages(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(app_sessions, tenant, [])
    await agent.end_call(call_id)

    with pytest.raises(Exception, match="ended"):
        await agent.handle_turn(call_id, "Hello")


# --- The agent must not claim what did not happen ------------------------------------


async def test_a_false_claim_is_stopped_and_the_model_corrected(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, llm, call_id = await _call(
        app_sessions,
        tenant,
        [say("Your booking has been confirmed."), say("I still need you to choose a time.")],
    )

    reply = await agent.handle_turn(call_id, "Book me in")

    assert reply.text == "I still need you to choose a time."
    assert llm.requests[1][-1].role == "system"
    events = await _events(app_sessions, tenant, call_id)
    errors = [e.payload for e in events if e.type is CallEventType.ERROR]
    assert errors == [{"kind": "false_claim", "detail": "Your booking has been confirmed."}]


async def test_a_model_that_keeps_claiming_falsely_hands_off(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    false_claim = say("Your booking has been confirmed.")
    agent, _, call_id = await _call(app_sessions, tenant, [false_claim, false_claim])

    reply = await agent.handle_turn(call_id, "Book me in")

    assert reply.handed_off is True
    assert "confirmed" not in reply.text
    assert await _bookings_on_call(app_sessions, tenant, call_id) == 0


async def test_a_true_claim_goes_through(app_sessions: Sessions, tenant: SeededTenant) -> None:
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [*HELD_AND_ASK, tool_call("confirm_booking"), say("Your booking has been confirmed.")],
    )

    await agent.handle_turn(call_id, "10 please")
    reply = await agent.handle_turn(call_id, "Yes, is that all you need?")

    assert reply.text == "Your booking has been confirmed."


async def test_moving_a_booking_to_its_own_time_is_not_a_change(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Seen on a real model: it "moved" a booking nowhere, then said it had moved it."""
    phone = random_e164()
    booked = await _existing_booking(app_sessions, tenant, phone)
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("reschedule", start=booked.start.strftime("%Y-%m-%dT%H:%M")),
            say("Your appointment has been moved."),
            say("What time would you like instead?"),
        ],
        phone,
    )

    reply = await agent.handle_turn(call_id, "Move it to Saturday")

    [result] = await _tool_results(app_sessions, tenant, call_id)
    assert result["error"]["code"] == "no_change"  # type: ignore[index]
    assert booked.start.strftime("%Y-%m-%dT%H:%M") in result["error"]["message"]  # type: ignore[index]
    assert reply.text == "What time would you like instead?"


async def test_a_failed_tool_does_not_count_as_a_change(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """The reschedule fails, so saying it worked is exactly the false claim to stop."""
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            tool_call("reschedule", start=TEN_LOCAL),
            say("Your appointment has been moved."),
            say("Sorry, I couldn't find a booking to move."),
        ],
    )

    reply = await agent.handle_turn(call_id, "Move my appointment")

    assert reply.text == "Sorry, I couldn't find a booking to move."


# --- No database connection is held while the model thinks --------------------------


class _LLMThatNeedsTheDatabase:
    """If the agent held a connection during chat(), this would wait for one forever."""

    def __init__(self, sessions: Sessions, tenant_id: uuid.UUID) -> None:
        self._sessions = sessions
        self._tenant_id = tenant_id

    async def chat(
        self, messages: Sequence[ChatMessage], tools: Sequence[ToolDefinition]
    ) -> ChatResponse:
        async with tenant_transaction(self._sessions, self._tenant_id) as session:
            await session.scalar(select(func.count()).select_from(Booking))
        return say(f"Saw {len(messages)} messages and {len(tools)} tools.")

    async def aclose(self) -> None:
        return None


async def test_no_connection_is_held_during_a_model_call(
    integration_settings: Settings, app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """On a CPU a model call takes many seconds; holding a connection would starve the API."""
    single = integration_settings.model_copy(update={"db_pool_size": 1, "db_pool_max_overflow": 0})
    engine = create_engine(single)
    sessions = create_session_factory(engine)
    try:
        agent = AgentService(
            sessions, _LLMThatNeedsTheDatabase(sessions, tenant.tenant_id), tenant.tenant_id
        )
        call = await agent.start_call(random_e164())

        reply = await agent.handle_turn(call.id, "Hello, I want to book")
    finally:
        await engine.dispose()

    assert reply.text.startswith("Saw")


# --- The API ------------------------------------------------------------------------


@pytest.fixture
async def agent_api(
    integration_settings: Settings, migrated: None
) -> AsyncIterator[tuple[httpx2.AsyncClient, ScriptedLLM]]:
    app = create_app(integration_settings)
    async with app.router.lifespan_context(app):
        llm = ScriptedLLM([say("Hello, how can I help?")])
        app.state.llm = llm
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, llm


async def test_a_manager_can_try_the_agent_over_the_api(
    agent_api: tuple[httpx2.AsyncClient, ScriptedLLM],
    integration_settings: Settings,
    tenant: SeededTenant,
) -> None:
    client, _ = agent_api
    headers = auth(integration_settings, tenant, Role.MANAGER)

    started = await client.post(
        "/api/v1/agent/calls", json={"caller_phone": random_e164()}, headers=headers
    )
    call_id = started.json()["call_id"]
    reply = await client.post(
        f"/api/v1/agent/calls/{call_id}/messages",
        json={"text": "Hi, I have a question"},
        headers=headers,
    )
    ended = await client.post(f"/api/v1/agent/calls/{call_id}/end", headers=headers)

    assert started.status_code == 201
    assert reply.json() == {"text": "Hello, how can I help?", "handed_off": False}
    assert ended.status_code == 200


async def test_staff_cannot_use_the_agent_api(
    agent_api: tuple[httpx2.AsyncClient, ScriptedLLM],
    integration_settings: Settings,
    tenant: SeededTenant,
) -> None:
    client, _ = agent_api
    headers = auth(integration_settings, tenant, Role.STAFF, tenant.staff_id)

    response = await client.post("/api/v1/agent/calls", json={}, headers=headers)

    assert response.status_code == 403


async def test_another_tenant_cannot_join_a_call(
    agent_api: tuple[httpx2.AsyncClient, ScriptedLLM],
    integration_settings: Settings,
    app_sessions: Sessions,
    tenant: SeededTenant,
) -> None:
    client, _ = agent_api
    started = await client.post(
        "/api/v1/agent/calls", json={}, headers=auth(integration_settings, tenant)
    )
    other = await seed_tenant(app_sessions)

    response = await client.post(
        f"/api/v1/agent/calls/{started.json()['call_id']}/messages",
        json={"text": "Hi"},
        headers=auth(integration_settings, other),
    )

    assert response.status_code == 404


# --- Two doctors who offer the same service -------------------------------------------

LOOK_UP = tool_call("check_availability", service=SERVICE, date=TEN_LOCAL[:10])


async def _staff_booked(sessions: Sessions, tenant: SeededTenant, call_id: uuid.UUID) -> list[str]:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        names = await session.scalars(
            select(Staff.display_name)
            .join(Booking, Booking.staff_id == Staff.id)
            .where(Booking.call_id == call_id)
        )
        return list(names)


@pytest.mark.parametrize("day_said", [False, True], ids=["before the day", "after the day"])
async def test_the_caller_is_asked_which_doctor(
    app_sessions: Sessions, two_doctors: SeededTenant, day_said: bool
) -> None:
    agent, _, call_id = await _call(app_sessions, two_doctors, [LOOK_UP, say("Which doctor?")])

    await agent.handle_turn(call_id, "A consultation" + (" on Monday" if day_said else ""))

    [result] = await _tool_results(app_sessions, two_doctors, call_id)
    assert result["ask_which_staff"] == ["Dr. Mehta", "Dr. Rao"]
    assert "times" not in result
    assert ("date" in result) is day_said


async def test_a_model_that_picks_the_doctor_itself_is_told_to_ask(
    app_sessions: Sessions, two_doctors: SeededTenant
) -> None:
    held = tool_call("hold_slot", service=SERVICE, start=TEN_LOCAL, staff="Dr. Rao")
    agent, _, call_id = await _call(app_sessions, two_doctors, [held, held, say("Which doctor?")])

    await agent.handle_turn(call_id, "A consultation on Monday at 10")

    results = await _tool_results(app_sessions, two_doctors, call_id)
    assert [_code(result) for result in results] == ["ask_which_staff", "ask_which_staff"]
    assert not await _has_live_hold(app_sessions, two_doctors, call_id)


@pytest.mark.parametrize("answer", ["Doctor Mehta", "Meta please", "Dr. Mehta, if I can"])
async def test_the_doctor_the_caller_names_is_the_one_booked(
    app_sessions: Sessions, two_doctors: SeededTenant, answer: str
) -> None:
    """Even when the model leaves the name out, or gives the other one."""
    agent, _, call_id = await _call(
        app_sessions,
        two_doctors,
        [
            LOOK_UP,
            tool_call("hold_slot", service=SERVICE, start=TEN_LOCAL, staff="Dr. Rao"),
            tool_call("confirm_booking"),
            say("Booked."),
        ],
    )

    await agent.handle_turn(call_id, "A consultation on Monday at 10")
    await agent.handle_turn(call_id, answer)
    await agent.handle_turn(call_id, "Yes")

    assert await _staff_booked(app_sessions, two_doctors, call_id) == ["Dr. Mehta"]


@pytest.mark.parametrize("answer", ["Any doctor", "Either is fine", "I don't mind", "Yes please"])
async def test_a_caller_who_does_not_choose_is_only_asked_once(
    app_sessions: Sessions, two_doctors: SeededTenant, answer: str
) -> None:
    agent, _, call_id = await _call(app_sessions, two_doctors, [LOOK_UP, *HELD_AND_ASK])

    await agent.handle_turn(call_id, "A consultation on Monday at 10")
    await agent.handle_turn(call_id, answer)

    results = await _tool_results(app_sessions, two_doctors, call_id)
    assert results[-1]["held"] is True


async def test_when_the_chosen_doctor_is_booked_the_other_is_offered_and_not_held(
    app_sessions: Sessions, two_doctors: SeededTenant
) -> None:
    await _someone_else_books(app_sessions, two_doctors, two_doctors.staff_id, TEN_AM)
    mehta = tool_call("hold_slot", service=SERVICE, start=TEN_LOCAL, staff="Dr. Mehta")
    agent, _, call_id = await _call(
        app_sessions,
        two_doctors,
        [
            LOOK_UP,
            mehta,
            say("Dr. Rao is booked at 10 AM. Would you like Dr. Mehta at 10 AM?"),
            mehta,
            tool_call("confirm_booking"),
            say("Booked."),
        ],
    )

    await agent.handle_turn(call_id, "A consultation with Dr. Rao on Monday at 10")

    looked_up, swapped = await _tool_results(app_sessions, two_doctors, call_id)
    assert looked_up["staff"] == "Dr. Rao"
    assert looked_up["already_booked"] is True
    assert looked_up["other_staff_free"] == ["Dr. Mehta"]
    assert "10 AM with Dr. Rao is already booked" in str(looked_up["next"])
    assert "ask if they want Dr. Mehta at 10 AM instead" in str(looked_up["next"])
    assert looked_up["free_times"]
    assert _code(swapped) == "slot_taken"  # still Dr. Rao: the caller hasn't agreed to Dr. Mehta
    assert not await _has_live_hold(app_sessions, two_doctors, call_id)

    await agent.handle_turn(call_id, "Yes, that's fine")
    await agent.handle_turn(call_id, "Yes")

    assert await _staff_booked(app_sessions, two_doctors, call_id) == ["Dr. Mehta"]


async def test_the_other_doctor_is_not_offered_when_they_are_booked_too(
    app_sessions: Sessions, two_doctors: SeededTenant
) -> None:
    await _book_everyone_at_ten(app_sessions, two_doctors)
    agent, _, call_id = await _call(app_sessions, two_doctors, [LOOK_UP, say("Booked.")])

    await agent.handle_turn(call_id, "A consultation with Dr. Rao on Monday at 10")

    [result] = await _tool_results(app_sessions, two_doctors, call_id)
    assert result["already_booked"] is True
    assert "other_staff_free" not in result


async def test_the_other_doctor_can_be_asked_for_without_their_name(
    app_sessions: Sessions, two_doctors: SeededTenant
) -> None:
    agent, _, call_id = await _call(
        app_sessions, two_doctors, [LOOK_UP, say("10 AM is free."), LOOK_UP, LOOK_UP, say("Free.")]
    )

    await agent.handle_turn(call_id, "A consultation with Dr. Rao on Monday at 10")
    await agent.handle_turn(call_id, "What about the other doctor?")

    results = await _tool_results(app_sessions, two_doctors, call_id)
    assert [result["staff"] for result in results] == ["Dr. Rao", "Dr. Mehta", "Dr. Mehta"]


async def test_a_doctor_with_no_times_that_day_means_offering_the_other(
    app_sessions: Sessions, two_doctors: SeededTenant
) -> None:
    tuesday = (TEN_AM + timedelta(days=1)).strftime("%Y-%m-%d")
    agent, _, call_id = await _call(
        app_sessions,
        two_doctors,
        [tool_call("check_availability", service=SERVICE, date=tuesday), say("Not Tuesday.")],
    )

    await agent.handle_turn(call_id, "A consultation with Dr. Rao on Tuesday")

    [result] = await _tool_results(app_sessions, two_doctors, call_id)
    assert result["other_staff_free"] == ["Dr. Mehta"]
    assert result["other_staff_times"] == ["9 AM to 4:30 PM"]


# --- The date is said with the day ------------------------------------------------------


async def test_the_date_is_added_when_the_model_says_only_the_day(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    agent, _, call_id = await _call(
        app_sessions,
        tenant,
        [
            LOOK_UP,
            say("What time suits you on Monday?"),
            tool_call("hold_slot", service=SERVICE, start=TEN_LOCAL),
            tool_call("confirm_booking"),
            say("Your slot has been booked on Monday at 10 AM."),
        ],
    )
    monday = spoken_day(TEN_AM.date())

    asked = await agent.handle_turn(call_id, "Can I have a consultation on Monday?")
    offered = await agent.handle_turn(call_id, "10 AM")
    booked = await agent.handle_turn(call_id, "Yes, can you book it?")

    assert asked.text == f"What time suits you on {monday}?"
    assert offered.text.endswith(f"on {monday} at 10 AM. Shall I book it for Priya?")
    assert booked.text == f"Your slot has been booked on {monday} at 10 AM."
    results = await _tool_results(app_sessions, tenant, call_id)
    assert [r["when"] for r in results[1:]] == [f"{monday} at 10 AM"] * 2


# --- Set questions are asked without the model -------------------------------------------


async def test_the_set_questions_cost_one_model_step_each(
    app_sessions: Sessions, two_doctors: SeededTenant
) -> None:
    phone = random_e164()
    async with tenant_transaction(app_sessions, two_doctors.tenant_id) as session:
        session.add(Customer(tenant_id=two_doctors.tenant_id, phone_e164=phone, name="Priya"))
    held = tool_call("hold_slot", service=SERVICE, start=TEN_LOCAL)
    agent, llm, call_id = await _call(
        app_sessions, two_doctors, [LOOK_UP, LOOK_UP, LOOK_UP, LOOK_UP, held], phone
    )
    monday = spoken_day(TEN_AM.date())

    said = [
        (await agent.handle_turn(call_id, words)).text
        for words in ("A consultation", "Dr. Rao", "Monday", "10 AM")
    ]

    assert said == [
        "We have Dr. Mehta and Dr. Rao for Consultation. Which one would you like to see?",
        "Which day would suit you?",
        f"What time on {monday} would suit you?",
        f"That's Consultation with Dr. Rao on {monday} at 10 AM. Shall I book it for Priya?",
    ]
    assert len(llm.requests) == 5
    assert await _bookings_on_call(app_sessions, two_doctors, call_id) == 0


# --- Misheard words, from a live call ---------------------------------------------------


async def test_a_misheard_word_does_not_start_a_cancellation(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    booked = await _existing_booking(app_sessions, tenant, phone)
    cancel = tool_call("cancel_booking", booking=booking_ref(booked.id))
    agent, _, call_id = await _call(
        app_sessions, tenant, [cancel, cancel, say("Book or cancel?"), cancel, say("Sure?")], phone
    )

    await agent.handle_turn(call_id, "Concelling.")
    await agent.handle_turn(call_id, "The second one")

    first, repeated, after_asking = await _tool_results(app_sessions, tenant, call_id)
    assert _code(first) == _code(repeated) == "not_asked_to_cancel"
    assert after_asking["awaiting_agreement"] == "cancel"


async def test_a_misheard_answer_is_understood_and_both_versions_are_logged(
    app_sessions: Sessions, two_doctors: SeededTenant
) -> None:
    agent, _, call_id = await _call(
        app_sessions, two_doctors, [LOOK_UP, LOOK_UP, LOOK_UP, say("4:30 PM is free.")]
    )

    await agent.handle_turn(call_id, "A consultation on Monday")
    asked = await agent.handle_turn(call_id, "That's a matter.")
    await agent.handle_turn(call_id, "for a 30")

    assert "What time" in asked.text
    results = await _tool_results(app_sessions, two_doctors, call_id)
    assert results[-1]["staff"] == "Dr. Mehta"
    assert results[-1]["requested_time_free"] is True
    events = await _events(app_sessions, two_doctors, call_id)
    said = [e.payload for e in events if e.type is CallEventType.CALLER_TURN]
    assert said[1:] == [
        {"text": "Dr. Mehta", "heard": "That's a matter."},
        {"text": "4:30", "heard": "for a 30"},
    ]


async def test_speech_recognition_is_given_the_clinics_words(
    app_sessions: Sessions, two_doctors: SeededTenant
) -> None:
    words = await AgentService(
        app_sessions, ScriptedLLM([]), two_doctors.tenant_id
    ).words_to_expect()

    for expected in ("Consultation", "Dr. Mehta", "Dr. Rao", "Wednesday"):
        assert expected in words


# --- The caller's name, which staff see on the bookings page ------------------------------


async def _name_saved(sessions: Sessions, tenant: SeededTenant, phone: str) -> str | None:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        name: str | None = await session.scalar(
            select(Customer.name).where(Customer.phone_e164 == phone)
        )
    return name


@pytest.mark.parametrize("from_model", ["Tanisha", None, "Unknown", "John"])
async def test_a_new_caller_is_asked_their_name_after_the_time_then_booked(
    app_sessions: Sessions, tenant: SeededTenant, from_model: str | None
) -> None:
    """Whatever the model passes on, the name saved is the one the caller gave."""
    phone = random_e164()
    named = {} if from_model is None else {"name": from_model}
    script = [*HELD_AND_ASK, tool_call("confirm_booking", **named), say("Booked.")]
    agent, _, call_id = await _call(app_sessions, tenant, script, phone, name=None)

    asked = await agent.handle_turn(call_id, "A consultation on Monday at 10")
    assert asked.text.endswith("at 10 AM. What name shall I book it under?")
    assert await _bookings_on_call(app_sessions, tenant, call_id) == 0
    await agent.handle_turn(call_id, "Tanisha.")

    assert await _bookings_on_call(app_sessions, tenant, call_id) == 1
    assert await _name_saved(app_sessions, tenant, phone) == "Tanisha"


async def test_a_caller_who_only_says_yes_is_asked_once_more_then_booked(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    confirm = tool_call("confirm_booking", name="Unknown")
    script = [*HELD_AND_ASK, confirm, confirm, say("Booked.")]
    phone = random_e164()
    agent, _, call_id = await _call(app_sessions, tenant, script, phone, name=None)

    await agent.handle_turn(call_id, "A consultation on Monday at 10")
    again = await agent.handle_turn(call_id, "Yes")
    assert again.text == "What name shall I book it under?"
    assert await _bookings_on_call(app_sessions, tenant, call_id) == 0
    await agent.handle_turn(call_id, "Yes please")

    assert await _bookings_on_call(app_sessions, tenant, call_id) == 1
    assert await _name_saved(app_sessions, tenant, phone) is None


async def test_a_name_given_earlier_in_the_call_is_not_asked_for_again(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    script = [*HELD_AND_ASK, tool_call("confirm_booking"), say("Booked.")]
    agent, _, call_id = await _call(app_sessions, tenant, script, phone, name=None)

    asked = await agent.handle_turn(call_id, "Hi, this is Priya. A consultation on Monday at 10")
    await agent.handle_turn(call_id, "Yes")

    assert asked.text.endswith("Shall I book it for Priya?")
    assert await _name_saved(app_sessions, tenant, phone) == "Priya"


async def test_a_known_caller_can_give_another_name(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    script = [*HELD_AND_ASK, tool_call("confirm_booking", name="Ravi")]
    agent, _, call_id = await _call(app_sessions, tenant, script, phone)

    asked = await agent.handle_turn(call_id, "A consultation on Monday at 10")
    await agent.handle_turn(call_id, "Yes, but my name is Ravi")

    assert asked.text.endswith("Shall I book it for Priya?")
    assert await _name_saved(app_sessions, tenant, phone) == "Ravi"


async def _names_booked(sessions: Sessions, tenant: SeededTenant, phone: str) -> list[str | None]:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        names = await session.scalars(
            select(Booking.customer_name)
            .join(Customer, Customer.id == Booking.customer_id)
            .where(Customer.phone_e164 == phone)
            .order_by(Booking.starts_at)
        )
        return list(names)


async def test_a_family_sharing_a_phone_each_keep_their_name(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    phone = random_e164()
    noon = tool_call("hold_slot", service=SERVICE, start=NOON_LOCAL)
    first, _, first_call = await _call(
        app_sessions, tenant, [*HELD_AND_ASK, tool_call("confirm_booking")], phone
    )
    await first.handle_turn(first_call, "A consultation on Monday at 10")
    await first.handle_turn(first_call, "Yes")
    second, _, second_call = await _call(
        app_sessions,
        tenant,
        [noon, tool_call("confirm_booking", name="Ravi")],
        phone,
        name=None,
    )
    await second.handle_turn(second_call, "A consultation on Monday at noon")
    await second.handle_turn(second_call, "No, my name is Ravi")
    third, llm, third_call = await _call(app_sessions, tenant, [say("Sure.")], phone, name=None)
    await third.handle_turn(third_call, "What do I have booked?")

    assert await _names_booked(app_sessions, tenant, phone) == ["Priya", "Ravi"]
    assert "10:00, for Priya;" in llm.requests[0][0].content


async def _own_name(sessions: Sessions, tenant: SeededTenant, phone: str) -> str | None:
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        name: str | None = await session.scalar(
            select(Customer.name).where(Customer.phone_e164 == phone)
        )
    return name


async def test_booking_for_someone_else_says_so_and_keeps_the_callers_own_name(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """From a live call: "No, I want for SEMA." renamed the caller, and the reply said no name."""
    phone = random_e164()
    script = [*HELD_AND_ASK, tool_call("confirm_booking", name="SEMA")]
    agent, llm, call_id = await _call(app_sessions, tenant, script, phone)

    await agent.handle_turn(call_id, "A consultation on Monday at 10")
    booked = await agent.handle_turn(call_id, "No, I want for SEMA.")

    monday = spoken_day(TEN_AM.date())
    assert booked.text == (
        f"Done. Consultation with Staff 0 on {monday} at 10 AM is booked for Sema. "
        "Is there anything else I can help with?"
    )
    assert len(llm.requests) == 2  # the model only chose to book; the app said so
    assert await _names_booked(app_sessions, tenant, phone) == ["Sema"]
    assert await _own_name(app_sessions, tenant, phone) == "Priya"
