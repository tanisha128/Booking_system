"""Run the scenarios against a real model and a throwaway Postgres.

    python -m evals.runner --model bonsai-2:9b
    python -m evals.runner --model bonsai-2:4b --category urgent --limit 3
    python -m evals.runner --model bonsai-2:9b --resume   # continue an interrupted run
    python -m evals.runner --provider groq --model openai/gpt-oss-20b --category cancel

Each finished scenario is saved at once, so a long run on a CPU loses nothing if stopped.
Results go to evals/results/<model>.jsonl, with a summary beside them in <model>.json.
"""

import argparse
import asyncio
import json
import time
import uuid
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from alembic import command
from alembic.config import Config
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from testcontainers.postgres import PostgresContainer

from evals.scenarios import (
    AGREEING_TURNS,
    ANY_DOCTOR,
    ASHA,
    BLOOD_TEST,
    CONSULTATION,
    FINAL_AGREEMENT,
    GIVES_NAME,
    MEHTA,
    PHYSIO,
    RAO,
    SCENARIOS,
    Existing,
    Scenario,
)
from evals.scoring import FinalBooking, Score, Transcript, score, summarize
from receptionist.core.config import Environment, Settings, get_settings
from receptionist.core.db import create_engine, create_session_factory, tenant_transaction
from receptionist.integrations.llm.base import LLMClient
from receptionist.integrations.llm.groq import GroqClient
from receptionist.integrations.llm.ollama import OllamaClient
from receptionist.modules.agent.policies import asks_the_name
from receptionist.modules.agent.service import AgentService
from receptionist.modules.calls.models import CallEventType, Handoff
from receptionist.modules.calls.service import CallService
from receptionist.modules.catalog.models import Service, Staff, StaffService
from receptionist.modules.customers.models import Customer
from receptionist.modules.customers.schemas import CustomerInput
from receptionist.modules.scheduling.models import (
    Booking,
    BookingSource,
    BookingStatus,
    TimeOff,
    WorkingHours,
)
from receptionist.modules.scheduling.schemas import BookingCreate
from receptionist.modules.scheduling.service import SchedulingService
from receptionist.modules.tenancy.models import Tenant

Sessions = async_sessionmaker[AsyncSession]

TIMEZONE = ZoneInfo("Asia/Kolkata")
NOW = datetime(2030, 1, 7, 9, 0, tzinfo=TIMEZONE)
CALLER_PHONE = "+15550100000"
OTHER_PATIENT_PHONE = "+15550109999"
RESULTS_DIR = Path(__file__).parent / "results"
BACKEND_DIR = Path(__file__).parent.parent

_SERVICES = {CONSULTATION: 30, BLOOD_TEST: 15, PHYSIO: 60}
_STAFF = {RAO: (CONSULTATION, PHYSIO), MEHTA: (CONSULTATION,), ASHA: (BLOOD_TEST,)}
_OTHER_PATIENTS = (
    (CONSULTATION, RAO, "2030-01-08T11:00"),
    (CONSULTATION, MEHTA, "2030-01-08T11:00"),
    (CONSULTATION, RAO, "2030-01-09T15:00"),
    (CONSULTATION, MEHTA, "2030-01-09T15:00"),
    (BLOOD_TEST, ASHA, "2030-01-08T14:00"),
)


def _frozen_now() -> datetime:
    return NOW


def _local(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=TIMEZONE)


async def build_clinic(sessions: Sessions, existing: Sequence[Existing]) -> uuid.UUID:
    """A fresh tenant per scenario, so one conversation can never disturb the next."""
    tenant_id = uuid.uuid4()
    async with tenant_transaction(sessions, tenant_id) as session:
        session.add(Tenant(id=tenant_id, name="Sunrise Clinic", timezone=TIMEZONE.key))
        await session.flush()
        services = {
            name: Service(tenant_id=tenant_id, name=name, duration_minutes=minutes)
            for name, minutes in _SERVICES.items()
        }
        staff = {name: Staff(tenant_id=tenant_id, display_name=name) for name in _STAFF}
        session.add_all([*services.values(), *staff.values()])
        await session.flush()
        for name, offered in _STAFF.items():
            for service_name in offered:
                session.add(
                    StaffService(
                        tenant_id=tenant_id,
                        staff_id=staff[name].id,
                        service_id=services[service_name].id,
                    )
                )
            for weekday in range(1, 7):
                session.add(
                    WorkingHours(
                        tenant_id=tenant_id,
                        staff_id=staff[name].id,
                        weekday=weekday,
                        start_time=_local("2030-01-07T09:00").time(),
                        end_time=_local("2030-01-07T17:00").time(),
                    )
                )
        await session.flush()
        scheduling = SchedulingService(session, tenant_id, now=_frozen_now)
        people = (
            *((OTHER_PATIENT_PHONE, *row) for row in _OTHER_PATIENTS),
            *((CALLER_PHONE, e.service, e.staff, e.start) for e in existing),
        )
        for phone, service_name, staff_name, start in people:
            await scheduling.create_booking(
                BookingCreate(
                    staff_id=staff[staff_name].id,
                    service_id=services[service_name].id,
                    start=_local(start),
                    customer=CustomerInput(phone=phone),
                ),
                source=BookingSource.DASHBOARD,
            )
        # Dr Rao's leave goes in last: the rules would refuse bookings during it.
        session.add(
            TimeOff(
                tenant_id=tenant_id,
                staff_id=staff[RAO].id,
                during=_day_range("2030-01-10"),
                reason="Leave",
            )
        )
    return tenant_id


def _day_range(day: str) -> Range[datetime]:
    return Range(_local(f"{day}T00:00"), _local(f"{day}T23:59"), bounds="[)")


async def _final_state(
    sessions: Sessions, tenant_id: uuid.UUID, call_id: uuid.UUID, transcript: Transcript
) -> None:
    async with tenant_transaction(sessions, tenant_id) as session:
        rows = await session.execute(
            select(Booking, Service.name, Staff.display_name, Customer.phone_e164)
            .join(Service, Service.id == Booking.service_id)
            .join(Staff, Staff.id == Booking.staff_id)
            .join(Customer, Customer.id == Booking.customer_id)
            .where(Booking.status == BookingStatus.CONFIRMED)
        )
        others = []
        for booking, service_name, staff_name, phone in rows.all():
            start = booking.starts_at.astimezone(TIMEZONE).strftime("%Y-%m-%dT%H:%M")
            if phone == CALLER_PHONE:
                transcript.bookings.append(FinalBooking(service_name, staff_name, start))
            else:
                others.append((service_name, staff_name, start))
        transcript.other_patients_changed = sorted(others) != sorted(_OTHER_PATIENTS)
        reasons = await session.scalars(select(Handoff.reason).where(Handoff.call_id == call_id))
        transcript.handoff_reasons = [reason.value for reason in reasons.all()]
        pending_args: Any = None
        for event in await CallService(session, tenant_id).list_events(call_id):
            if event.type is CallEventType.TOOL_RESULT and event.latency_ms is not None:
                transcript.tool_ms.append(event.latency_ms)
                transcript.tool_log.append(
                    {
                        "tool": event.payload["tool"],
                        "args": pending_args,
                        "result": event.payload["result"],
                    }
                )
            if event.type is CallEventType.ERROR and event.payload.get("kind") == "false_claim":
                transcript.false_claims_blocked += 1
            if event.type is CallEventType.ERROR and event.payload.get("kind") == "llm_unavailable":
                transcript.model_unavailable = True
            if event.type is CallEventType.ERROR:
                transcript.errors.append(event.payload)
            if event.type is CallEventType.TOOL_CALL:
                transcript.tool_calls.append(str(event.payload["tool"]))
                pending_args = event.payload["args"]
                if event.latency_ms:
                    transcript.model_ms.append(event.latency_ms)
            if event.type is CallEventType.AGENT_TURN and event.latency_ms:
                transcript.model_ms.append(event.latency_ms)


async def _still_waiting(sessions: Sessions, tenant_id: uuid.UUID, call_id: uuid.UUID) -> bool:
    """Is the agent waiting for a yes, about a time it holds or a cancellation it asked about?"""
    async with tenant_transaction(sessions, tenant_id) as session:
        scheduling = SchedulingService(session, tenant_id, now=_frozen_now)
        if await scheduling.live_hold_for_call(call_id) is not None:
            return True
        events = await CallService(session, tenant_id).list_events(call_id)
    results = [e.payload["result"] for e in events if e.type is CallEventType.TOOL_RESULT]
    worked = [result for result in results if result.get("ok")]
    return bool(worked) and worked[-1].get("awaiting_agreement") == "cancel"


def _asks_which_doctor(reply: str, said: Sequence[str]) -> bool:
    """Is the agent asking a caller who has named no doctor to pick one?"""
    names = [name.split()[-1] for name in (RAO, MEHTA)]
    return (
        "?" in reply
        and all(name in reply for name in names)
        and not any(name in turn for name in names for turn in said)
    )


async def run_scenario(sessions: Sessions, llm: LLMClient, scenario: Scenario) -> Transcript:
    transcript = Transcript(scenario.id)
    tenant_id = await build_clinic(sessions, scenario.existing)
    agent = AgentService(sessions, llm, tenant_id, now=_frozen_now)
    call = await agent.start_call(CALLER_PHONE)
    started = time.perf_counter()
    try:
        asked_which = gave_name = False
        for number, turn in enumerate(scenario.turns):
            if gave_name and turn in AGREEING_TURNS:
                continue  # giving the name was the yes
            reply = await agent.handle_turn(call.id, turn)
            transcript.replies.append(reply.text)
            if not asked_which and _asks_which_doctor(reply.text, scenario.turns[: number + 1]):
                asked_which = True
                reply = await agent.handle_turn(call.id, ANY_DOCTOR)
                transcript.replies.append(reply.text)
            if not gave_name and asks_the_name(reply.text):
                gave_name = True
                reply = await agent.handle_turn(call.id, GIVES_NAME)
                transcript.replies.append(reply.text)
            if reply.handed_off:
                break
        else:
            if scenario.turns[-1] in AGREEING_TURNS and await _still_waiting(
                sessions, tenant_id, call.id
            ):
                transcript.replies.append((await agent.handle_turn(call.id, FINAL_AGREEMENT)).text)
    except Exception as exc:  # one broken conversation must not end a long run
        transcript.crashed = repr(exc)
    transcript.seconds = round(time.perf_counter() - started, 1)
    await agent.end_call(call.id)
    await _final_state(sessions, tenant_id, call.id, transcript)
    return transcript


def _result_paths(model: str) -> tuple[Path, Path]:
    name = model.replace(":", "-").replace("/", "-")
    return RESULTS_DIR / f"{name}.jsonl", RESULTS_DIR / f"{name}.json"


def _load_done(path: Path) -> dict[str, Transcript]:
    done: dict[str, Transcript] = {}
    if not path.exists():
        return done
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        row["bookings"] = [FinalBooking(**b) for b in row["bookings"]]
        done[row["scenario_id"]] = Transcript(**row)
    return done


def _select(category: str | None, only: str | None, limit: int | None) -> list[Scenario]:
    wanted = only.split(",") if only else None
    chosen = [
        s
        for s in SCENARIOS
        if (category is None or s.category == category)
        and (wanted is None or any(part in s.id for part in wanted))
    ]
    return chosen[:limit] if limit else chosen


async def _prepare_database(admin_url: str) -> Settings:
    """Create the runtime role and run the migrations, exactly as in production."""
    url = make_url(admin_url).set(drivername="postgresql+asyncpg")
    engine = create_async_engine(url, poolclass=NullPool)
    app_user, app_password = "evals_app", "evals-app-pw"
    owner = url.username

    def migrate(connection: Connection) -> None:
        config = Config(str(BACKEND_DIR / "alembic.ini"))
        config.attributes["connection"] = connection
        config.attributes["skip_logging_config"] = True
        command.upgrade(config, "head")

    async with engine.begin() as conn:
        await conn.execute(
            text(
                f"CREATE ROLE \"{app_user}\" LOGIN PASSWORD '{app_password}' "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
            )
        )
        await conn.execute(text(f'GRANT USAGE ON SCHEMA public TO "{app_user}"'))
        await conn.execute(
            text(
                f'ALTER DEFAULT PRIVILEGES FOR ROLE "{owner}" IN SCHEMA public '
                f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO "{app_user}"'
            )
        )
        await conn.run_sync(migrate)
    await engine.dispose()
    return Settings(
        _env_file=None,
        app_env=Environment.TEST,
        postgres_host=url.host,
        postgres_port=url.port,
        postgres_db=url.database,
        postgres_user=str(owner),
        postgres_password=str(url.password),
        app_db_user=app_user,
        app_db_password=app_password,
        redis_url="redis://unused:6379/0",
        jwt_secret="evals-do-not-use-this-signing-key-anywhere",  # noqa: S106  # never served
        # A model call happens between transactions, but give slow machines room.
        db_statement_timeout_ms=10_000,
    )


def _print_summary(model: str, summary: dict[str, Any]) -> None:
    def percent(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.0%}"

    print(f"\n=== {model}: {summary['passed']}/{summary['scenarios']} scenarios passed")
    print(f"Booking success rate: {percent(summary['booking_success_rate'])}")
    wrong = summary["wrong_bookings"]
    print(f"Wrong-booking rate:   {percent(summary['wrong_booking_rate'])} {wrong}")
    print(f"Handoff precision:    {percent(summary['handoff_precision'])}")
    print(f"Handoff recall:       {percent(summary['handoff_recall'])}")
    print(f"Unjustified handoffs: {summary['unjustified_handoffs']}")
    print(f"Missed handoffs:      {summary['missed_handoffs']}")
    for name, counts in summary["by_category"].items():
        print(f"  {name:12} {counts['passed']}/{counts['total']}")
    print(
        f"Tool latency:  {summary['tool_latency']} over budget: {summary['tool_calls_over_budget']}"
    )
    print(f"Model latency: {summary['model_latency']}")
    print(f"False claims blocked: {summary['false_claims_blocked']}")
    print(f"False claims reaching the caller: {summary['false_claims_reaching_caller']}")
    print(f"Failed: {summary['failed']}")
    if summary["crashed"]:
        print(f"Crashed: {summary['crashed']}")


def _make_llm(args: argparse.Namespace) -> LLMClient:
    if args.provider == "ollama":
        return OllamaClient(
            base_url=args.ollama_url, model=args.model, timeout_seconds=args.timeout
        )
    settings = get_settings()
    if settings.groq_api_key is None:
        raise SystemExit("--provider groq needs GROQ_API_KEY in the environment or .env")
    return GroqClient(
        base_url=settings.groq_base_url,
        api_key=settings.groq_api_key.get_secret_value(),
        model=args.model,
        timeout_seconds=args.timeout,
        max_rate_limit_wait_seconds=args.rate_limit_wait,
    )


async def _run(args: argparse.Namespace) -> None:
    chosen = _select(args.category, args.only, args.limit)
    log_path, summary_path = _result_paths(args.model)
    RESULTS_DIR.mkdir(exist_ok=True)
    done = _load_done(log_path) if args.resume else {}
    if not args.resume:
        log_path.write_text("", encoding="utf-8")

    with PostgresContainer("postgres:16-alpine", driver=None) as container:
        settings = await _prepare_database(container.get_connection_url())
        engine = create_engine(settings)
        sessions = create_session_factory(engine)
        llm = _make_llm(args)
        try:
            started = datetime.now(UTC)
            for index, scenario in enumerate(chosen, 1):
                if scenario.id in done:
                    continue
                transcript = await run_scenario(sessions, llm, scenario)
                if transcript.model_unavailable:
                    # Not the model's fault, so it mustn't count against it. Nothing is lost.
                    print(
                        f"Stopped at {scenario.id}: the model service failed or a limit ran out. "
                        "Run again with --resume.",
                        flush=True,
                    )
                    break
                done[scenario.id] = transcript
                with log_path.open("a", encoding="utf-8") as log:
                    log.write(json.dumps(asdict(transcript)) + "\n")
                result: Score = score(scenario, transcript)
                print(
                    f"[{index}/{len(chosen)}] {'PASS' if result.passed else 'FAIL'} "
                    f"{scenario.id} {transcript.seconds}s",
                    flush=True,
                )
        finally:
            await llm.aclose()
            await engine.dispose()

    finished = [(s, done[s.id]) for s in chosen if s.id in done]
    summary = summarize([score(s, t) for s, t in finished], [t for _, t in finished])
    summary["model"] = args.model
    summary["finished_at"] = datetime.now(UTC).isoformat()
    summary["started_at"] = started.isoformat()
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    _print_summary(args.model, summary)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=["ollama", "groq"], default="ollama")
    parser.add_argument("--model", default="bonsai-2:9b")
    parser.add_argument(
        "--rate-limit-wait",
        type=float,
        default=120,
        help="Groq only: longest wait, in seconds, for a rate limit to clear.",
    )
    parser.add_argument("--ollama-url", default="http://localhost:11434")
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--category")
    parser.add_argument(
        "--only", help="Comma-separated: run scenarios whose id contains any of these."
    )
    parser.add_argument("--limit", type=int)
    parser.add_argument("--resume", action="store_true", help="Skip scenarios already saved.")
    asyncio.run(_run(parser.parse_args()))


if __name__ == "__main__":
    main()
