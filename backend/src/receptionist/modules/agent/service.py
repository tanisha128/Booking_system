"""The conversation loop: one caller message in, one reply out.

No database transaction is held while the model runs, which can take many seconds.
Conversation history is rebuilt from call_events on every turn, so the audit log is the
only state: a call can be replayed exactly, and any API process can serve the next turn.
"""

import json
import logging
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from receptionist.core.db import tenant_transaction
from receptionist.core.errors import InvalidRequestError
from receptionist.integrations.llm.base import (
    ChatMessage,
    LLMBadToolCallError,
    LLMClient,
    LLMError,
    LLMUnavailableError,
    ToolCall,
)
from receptionist.modules.agent.policies import (
    ALREADY_HANDED_OFF_MESSAGE,
    MAX_INVALID_TOOL_CALLS,
    WEEKDAYS,
    HandoffDecision,
    callers_name,
    check_agent_reply,
    check_caller_message,
    claims_a_change,
    correct_weekdays,
    greeting_reply,
    handoff_message,
    has_asked_for_something,
    is_just_a_greeting,
    is_just_acknowledgement,
    is_just_filler,
    is_unfinished,
    low_confidence,
    meant,
    not_caught_reply,
    question_about,
    question_from_tool,
    too_many_fillers,
    usable_name,
    which_service_reply,
    with_dates,
    without_repeats,
)
from receptionist.modules.agent.prompts import build_system_prompt
from receptionist.modules.agent.schemas import AgentReply
from receptionist.modules.agent.tools import (
    TOOL_DEFINITIONS,
    CallContext,
    ToolExecutor,
    spoken_turns,
)
from receptionist.modules.calls.models import CallChannel, CallEventType, CallStatus
from receptionist.modules.calls.schemas import CallEventRead, CallRead
from receptionist.modules.calls.service import CallService, HandoffService
from receptionist.modules.catalog.service import CatalogService
from receptionist.modules.customers.service import CustomerService
from receptionist.modules.scheduling.service import SchedulingService
from receptionist.modules.tenancy.service import TenancyService

logger = logging.getLogger(__name__)

MAX_MODEL_STEPS_PER_TURN = 6
MAX_WORDS_TO_EXPECT = 500  # characters; the last reply is added to this
MAX_HISTORY_EVENTS = 30  # keeps long calls inside the model's context window
_CHANGING_TOOLS = {"confirm_booking", "reschedule", "cancel_booking"}
_SAY_SOMETHING = "Your reply was empty. Reply to the caller now, in one or two sentences."
_CALL_THE_TOOL_PROPERLY = (
    "Your last tool call could not be read. Call the tool again with valid JSON arguments, "
    "or reply to the caller."
)
_NOTHING_CHANGED = (
    "Correction: no booking has been changed on this call. Do not say it has. "
    "Call the right tool now, or tell the caller what still needs doing."
)
# A vague correction wasn't enough: a real model kept saying "has been moved. Is that okay?"
_NOT_YET = {
    "move": (
        "Correction: the move has not happened yet. Do not say it has. "
        "Ask the caller a question instead, like: Shall I move it to that time?"
    ),
    "cancel": (
        "Correction: nothing has been cancelled yet. Do not say it has. "
        "Ask the caller a question instead, like: Shall I cancel it?"
    ),
}

_HISTORY_TYPES = {
    CallEventType.CALLER_TURN,
    CallEventType.AGENT_TURN,
    CallEventType.TOOL_CALL,
    CallEventType.TOOL_RESULT,
    CallEventType.BARGE_IN,
}


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _tool_text(result: object) -> str:
    """Compact JSON: every character is more for the model to read on each later turn."""
    return json.dumps(result, separators=(",", ":"))


def _elapsed_ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


def _interrupted_note(event: CallEventRead) -> str:
    """The log has the whole reply, but the model must know the caller didn't hear it all."""
    heard = str(event.payload["heard"])
    if not heard:
        return "The caller spoke before hearing your last reply. Don't assume they know it."
    return f'The caller interrupted your last reply. They only heard about: "{heard}"'


def history_from_events(events: Sequence[CallEventRead]) -> list[ChatMessage]:
    """The conversation so far, exactly as it was logged."""
    relevant = [event for event in events if event.type in _HISTORY_TYPES][-MAX_HISTORY_EVENTS:]
    messages: list[ChatMessage] = []
    for event in relevant:
        if event.type is CallEventType.CALLER_TURN:
            messages.append(ChatMessage("user", str(event.payload["text"])))
        elif event.type is CallEventType.AGENT_TURN:
            messages.append(ChatMessage("assistant", str(event.payload["text"])))
        elif event.type is CallEventType.TOOL_CALL:
            call = ToolCall(str(event.payload["tool"]), dict(event.payload["args"]))
            messages.append(ChatMessage("assistant", tool_calls=(call,)))
        elif event.type is CallEventType.BARGE_IN:
            messages.append(ChatMessage("system", _interrupted_note(event)))
        else:
            messages.append(
                ChatMessage(
                    "tool",
                    _tool_text(event.payload["result"]),
                    tool_name=str(event.payload["tool"]),
                )
            )
    # A window that starts on a tool result has lost the call it answers.
    while messages and messages[0].role == "tool":
        messages.pop(0)
    return messages


class AgentService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        llm: LLMClient,
        tenant_id: uuid.UUID,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._sessions = sessions
        self._llm = llm
        self._tenant_id = tenant_id
        self._now = now

    async def start_call(self, caller_phone: str | None) -> CallRead:
        async with tenant_transaction(self._sessions, self._tenant_id) as session:
            return await CallService(session, self._tenant_id).start_call(
                channel=CallChannel.WEBRTC, caller_phone=caller_phone
            )

    async def end_call(self, call_id: uuid.UUID) -> CallRead:
        async with tenant_transaction(self._sessions, self._tenant_id) as session:
            return await CallService(session, self._tenant_id).end_call(call_id)

    async def greet(self, call_id: uuid.UUID) -> str:
        """The opening line of a spoken call, logged like any other reply.

        A caller we know by their number is greeted by name, and welcomed back if they've
        been in before.
        """
        async with tenant_transaction(self._sessions, self._tenant_id) as session:
            tenant = await TenancyService(session, self._tenant_id).get_tenant()
            call = await CallService(session, self._tenant_id).get_call(call_id)
            name, visits = None, 0
            if call.customer_id is not None:
                customer = await CustomerService(session, self._tenant_id).get(call.customer_id)
                name = usable_name(customer.name, tenant.name)
                scheduling = SchedulingService(session, self._tenant_id, now=self._now)
                visits = await scheduling.past_visits(call.customer_id)
        if name is None:
            text = f"Hello, you've reached {tenant.name}. How can I help you today?"
        elif visits:
            text = f"Hello {name}, welcome back to {tenant.name}. How can I help you today?"
        else:
            text = f"Hello {name}, you've reached {tenant.name}. How can I help you today?"
        await self.say(call_id, text)
        return text

    async def say(self, call_id: uuid.UUID, text: str) -> None:
        """Log something fixed said to the caller, so a replay shows all they heard."""
        await self._say(call_id, text, 0)

    async def record(
        self,
        call_id: uuid.UUID,
        event_type: CallEventType,
        payload: dict[str, Any],
        latency_ms: int | None = None,
    ) -> None:
        await self._record(call_id, event_type, payload, latency_ms)

    async def handle_turn(self, call_id: uuid.UUID, text: str) -> AgentReply:
        call, events = await self._load_call(call_id)
        if call.status is not CallStatus.IN_PROGRESS:
            raise InvalidRequestError("This call has ended.")
        heard = text
        text = await self._what_they_meant(heard, events)
        payload = {"text": text} if text == heard else {"text": text, "heard": heard}
        await self._record(call_id, CallEventType.CALLER_TURN, payload)
        if any(event.type is CallEventType.HANDOFF for event in events):
            return await self._say(call_id, ALREADY_HANDED_OFF_MESSAGE, 0, handed_off=True)

        earlier_callers = [
            str(e.payload["text"]) for e in events if e.type is CallEventType.CALLER_TURN
        ]
        decision = check_caller_message(text, earlier_callers)
        if decision is not None:
            return await self._hand_off(call_id, decision)
        if is_just_filler(text) or is_unfinished(text):
            too_many = too_many_fillers([*earlier_callers, text])
            if too_many is not None:
                return await self._hand_off(call_id, too_many)
            replies = [str(e.payload["text"]) for e in events if e.type is CallEventType.AGENT_TURN]
            _, services = await self._clinic()
            reply = not_caught_reply(earlier_callers, replies[-1] if replies else None, services)
            return await self._say(call_id, reply, 0)
        if is_just_acknowledgement(text) and not has_asked_for_something(earlier_callers):
            too_many = too_many_fillers([*earlier_callers, text])
            if too_many is not None:
                return await self._hand_off(call_id, too_many)
            _, services = await self._clinic()
            return await self._say(call_id, which_service_reply(services), 0)
        if not earlier_callers and is_just_a_greeting(text):
            return await self._say(call_id, greeting_reply(*await self._clinic()), 0)
        return await self._run_model(call)

    async def _what_they_meant(self, heard: str, events: Sequence[CallEventRead]) -> str:
        replies = [str(e.payload["text"]) for e in events if e.type is CallEventType.AGENT_TURN]
        if not replies or "?" not in replies[-1]:
            return heard
        async with tenant_transaction(self._sessions, self._tenant_id) as session:
            staff = await CatalogService(session, self._tenant_id).list_staff()
        return meant(heard, replies[-1], [s.display_name for s in staff if s.is_active])

    async def words_to_expect(self) -> str:
        """What callers here are likely to say, for speech recognition to listen out for."""
        async with tenant_transaction(self._sessions, self._tenant_id) as session:
            tenant = await TenancyService(session, self._tenant_id).get_tenant()
            catalog = CatalogService(session, self._tenant_id)
            services = [s.name for s in await catalog.list_services() if s.is_active]
            staff = [s.display_name for s in await catalog.list_staff() if s.is_active]
        lists = (services, staff, WEEKDAYS, ("10 AM", "2 PM", "4:30 PM"))
        words = " ".join(f"{', '.join(names)}." for names in lists if names)
        return f"{tenant.name}. {words}"[:MAX_WORDS_TO_EXPECT]

    async def _clinic(self) -> tuple[str, list[str]]:
        """The clinic's name and the services it offers now, for replies made in code."""
        async with tenant_transaction(self._sessions, self._tenant_id) as session:
            tenant = await TenancyService(session, self._tenant_id).get_tenant()
            services = await CatalogService(session, self._tenant_id).list_services()
        return tenant.name, [s.name for s in services if s.is_active]

    async def _run_model(self, call: CallRead) -> AgentReply:
        context = CallContext(
            tenant_id=self._tenant_id,
            call_id=call.id,
            caller_phone=call.caller_phone,
            customer_id=call.customer_id,
        )
        executor = ToolExecutor(self._sessions, context, self._now)
        system, today, booked_days, caller_name = await self._system_prompt(context)
        _, events = await self._load_call(call.id)
        messages = [ChatMessage("system", system), *history_from_events(events)]
        earlier_replies = [
            str(e.payload["text"]) for e in events if e.type is CallEventType.AGENT_TURN
        ]
        caller_name = callers_name(spoken_turns(events)) or caller_name
        invalid_calls = 0
        anything_changed = any(_changed_a_booking(event) for event in events)
        proposal = _proposal_in(events)
        caller_words = next(
            str(e.payload["text"]) for e in reversed(events) if e.type is CallEventType.CALLER_TURN
        )
        results_this_turn: list[dict[str, Any]] = []
        days_this_turn: list[date] = []
        days_this_call = [
            day
            for e in events
            if e.type is CallEventType.TOOL_RESULT
            for day in _days_in(e.payload["result"])
        ]
        corrected = False
        asked_again = False
        retried_tool_call = False
        for _ in range(MAX_MODEL_STEPS_PER_TURN):
            started = time.perf_counter()
            try:
                response = await self._llm.chat(messages, TOOL_DEFINITIONS)
            except LLMError as exc:
                if isinstance(exc, LLMBadToolCallError) and not retried_tool_call:
                    # Groq's model now and then writes a tool call that can't be read. Asking
                    # once more nearly always works, so the caller isn't passed to a person.
                    await self._record(call.id, CallEventType.ERROR, {"kind": "bad_tool_call"})
                    retried_tool_call = True
                    messages.append(ChatMessage("system", _CALL_THE_TOOL_PROPERLY))
                    continue
                logger.warning("model failed", exc_info=True)
                kind = "llm_unavailable" if isinstance(exc, LLMUnavailableError) else "llm"
                await self._record(call.id, CallEventType.ERROR, {"kind": kind, "detail": str(exc)})
                return await self._hand_off(call.id, low_confidence())
            model_ms = _elapsed_ms(started)
            if not response.tool_calls:
                days = [*(days_this_turn or days_this_call), *booked_days]
                content = with_dates(correct_weekdays(response.content, today), days)
                content = without_repeats(content)
                response = replace(response, content=content)
                if claims_a_change(response.content) and (
                    proposal is not None or not anything_changed
                ):
                    # The caller would believe this, so it must not reach them.
                    await self._record(
                        call.id,
                        CallEventType.ERROR,
                        {"kind": "false_claim", "detail": response.content},
                    )
                    if corrected and proposal is not None:
                        # Nothing is wrong except the wording, so a person isn't needed.
                        return await self._say(call.id, question_about(proposal), model_ms)
                    if corrected:
                        return await self._hand_off(call.id, low_confidence())
                    corrected = True
                    messages.append(ChatMessage("assistant", response.content))
                    correction = (
                        _NOT_YET[proposal["awaiting_agreement"]] if proposal else _NOTHING_CHANGED
                    )
                    messages.append(ChatMessage("system", correction))
                    continue
                if not response.content.strip() and not asked_again:
                    # Groq's model once answered a tool result with nothing at all. Asking once
                    # more is cheaper for the caller than being passed to a person.
                    await self._record(call.id, CallEventType.ERROR, {"kind": "empty_reply"})
                    asked_again = True
                    messages.append(ChatMessage("system", _SAY_SOMETHING))
                    continue
                decision = check_agent_reply(response.content, earlier_replies)
                if decision is not None:
                    await self._record(
                        call.id,
                        CallEventType.ERROR,
                        {"kind": "reply_blocked", "detail": response.content},
                    )
                    return await self._hand_off(call.id, decision)
                return await self._say(call.id, response.content, model_ms)
            for tool_call in response.tool_calls:
                await self._record(
                    call.id,
                    CallEventType.TOOL_CALL,
                    {"tool": tool_call.name, "args": tool_call.arguments},
                    model_ms,
                )
                result = await self._run_tool(call.id, executor, tool_call)
                results_this_turn.append(result)
                days_this_turn += _days_in(result)
                if tool_call.name == "handoff_to_human" and result.get("ok"):
                    message = handoff_message(str(tool_call.arguments.get("reason")))
                    return await self._say(call.id, message, 0, handed_off=True)
                if _made_a_change(tool_call.name, result):
                    anything_changed = True
                proposal = _proposal_after(proposal, tool_call.name, result)
                if _is_invalid_call(result):
                    invalid_calls += 1
                messages.append(ChatMessage("assistant", tool_calls=(tool_call,)))
                messages.append(ChatMessage("tool", _tool_text(result), tool_name=tool_call.name))
            if invalid_calls >= MAX_INVALID_TOOL_CALLS:
                return await self._hand_off(call.id, low_confidence())
            question = question_from_tool(results_this_turn, caller_words, caller_name=caller_name)
            if question is not None:
                decision = check_agent_reply(question, earlier_replies)
                if decision is not None:
                    return await self._hand_off(call.id, decision)
                return await self._say(call.id, question, 0)
        logger.warning("model did not finish its turn", extra={"call_id": str(call.id)})
        return await self._hand_off(call.id, low_confidence())

    async def _run_tool(
        self, call_id: uuid.UUID, executor: ToolExecutor, tool_call: ToolCall
    ) -> dict[str, Any]:
        started = time.perf_counter()
        result = await executor.execute(tool_call.name, tool_call.arguments)
        await self._record(
            call_id,
            CallEventType.TOOL_RESULT,
            {"tool": tool_call.name, "result": result},
            _elapsed_ms(started),
        )
        return result

    async def _system_prompt(
        self, context: CallContext
    ) -> tuple[str, date, list[date], str | None]:
        """The prompt, then today, the days they are booked, and their name if we have it."""
        async with tenant_transaction(self._sessions, self._tenant_id) as session:
            catalog = CatalogService(session, self._tenant_id)
            tenancy = TenancyService(session, self._tenant_id)
            tenant = await tenancy.get_tenant()
            bookings = []
            caller_name = None
            caller_visits = 0
            if context.customer_id is not None:
                scheduling = SchedulingService(session, self._tenant_id, now=self._now)
                bookings = await scheduling.upcoming_for_customer(context.customer_id)
                caller_visits = await scheduling.past_visits(context.customer_id)
                customer = await CustomerService(session, self._tenant_id).get(context.customer_id)
                caller_name = usable_name(customer.name, tenant.name)
            timezone = await tenancy.timezone()
            prompt = build_system_prompt(
                clinic_name=tenant.name,
                now=self._now(),
                timezone=timezone,
                services=await catalog.list_services(),
                staff=await catalog.list_staff(),
                bookings=bookings,
                caller_name=caller_name,
                caller_visits=caller_visits,
            )
            today = self._now().astimezone(timezone).date()
            booked_days = [b.start.astimezone(timezone).date() for b in bookings]
            return prompt, today, booked_days, caller_name

    async def _load_call(self, call_id: uuid.UUID) -> tuple[CallRead, list[CallEventRead]]:
        async with tenant_transaction(self._sessions, self._tenant_id) as session:
            calls = CallService(session, self._tenant_id)
            return await calls.get_call(call_id), await calls.list_events(call_id)

    async def _record(
        self,
        call_id: uuid.UUID,
        event_type: CallEventType,
        payload: dict[str, Any],
        latency_ms: int | None = None,
    ) -> None:
        """In its own transaction, so the log survives whatever the action did."""
        async with tenant_transaction(self._sessions, self._tenant_id) as session:
            await CallService(session, self._tenant_id).record_event(
                call_id, event_type, payload, latency_ms
            )

    async def _say(
        self, call_id: uuid.UUID, text: str, latency_ms: int, *, handed_off: bool = False
    ) -> AgentReply:
        await self._record(call_id, CallEventType.AGENT_TURN, {"text": text}, latency_ms)
        return AgentReply(text=text, handed_off=handed_off)

    async def _hand_off(self, call_id: uuid.UUID, decision: HandoffDecision) -> AgentReply:
        async with tenant_transaction(self._sessions, self._tenant_id) as session:
            await HandoffService(session, self._tenant_id).create_handoff(
                call_id, decision.reason, decision.notes
            )
        return await self._say(call_id, decision.message, 0, handed_off=True)


def _days_in(result: dict[str, Any]) -> list[date]:
    """The day a tool result is about, if it is about one."""
    day = result.get("date") or result.get("start")
    return [date.fromisoformat(str(day)[:10])] if day else []


def _changed_a_booking(event: CallEventRead) -> bool:
    if event.type is not CallEventType.TOOL_RESULT:
        return False
    return _made_a_change(str(event.payload["tool"]), event.payload["result"])


def _proposal_after(
    current: dict[str, Any] | None, tool: str, result: dict[str, Any]
) -> dict[str, Any] | None:
    """The change waiting for the caller's yes once this tool has run, if there is one."""
    if tool not in _CHANGING_TOOLS | {"hold_slot"} or not result.get("ok"):
        return current
    return result if result.get("awaiting_agreement") else None


def _proposal_in(events: Sequence[CallEventRead]) -> dict[str, Any] | None:
    current: dict[str, Any] | None = None
    for event in events:
        if event.type is CallEventType.TOOL_RESULT:
            current = _proposal_after(current, str(event.payload["tool"]), event.payload["result"])
    return current


def _made_a_change(tool: str, result: dict[str, Any]) -> bool:
    """A proposed move is only a question for the caller. Nothing has changed yet."""
    done = result.get("ok") and not result.get("awaiting_agreement")
    return tool in _CHANGING_TOOLS and bool(done)


def _is_invalid_call(result: dict[str, Any]) -> bool:
    if result.get("ok"):
        return False
    return result.get("error", {}).get("code") in {"invalid_arguments", "unknown_tool"}
