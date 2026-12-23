"""Requirement 3: hot-path queries stay index lookups even under RLS.

RLS limits which operators may be used as index conditions (only leakproof
ones), so these tests EXPLAIN the canonical query shapes as the runtime role and
assert the time bound is an index condition, not a filter over all history. The
staff member first gets months of past bookings, as a busy clinic would have, and
sequential scans are disabled so tiny tables still report the index they would use.
"""

import statistics
import time
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncEngine

from receptionist.core.db import tenant_transaction
from receptionist.modules.calls.models import CallChannel, CallStatus
from receptionist.modules.scheduling.models import MAX_BOOKING_DURATION
from receptionist.modules.scheduling.repository import confirmed_bookings_statement
from receptionist.modules.scheduling.service import SchedulingService
from tests.integration.factories import BASE_TIME, SeededTenant, Sessions, seed_tenant

WINDOW_START = BASE_TIME
WINDOW_END = BASE_TIME + timedelta(hours=9)
PAST_BOOKINGS = 3000
PAST_CALLS = 3000
PAST_CUSTOMERS = 3000

QUERIES = {
    "availability": (
        """
        SELECT id FROM bookings
        WHERE staff_id = :staff_id AND status = 'confirmed'
          AND starts_at >= :lookback AND starts_at < :window_end
          AND during && tstzrange(:window_start, :window_end)
        """,
        # Either is a bounded scan; the planner picks by staff selectivity.
        {"ix_bookings_tenant_id_staff_id_starts_at", "ix_bookings_tenant_id_starts_at"},
        "starts_at",
    ),
    "dashboard-day": (
        """
        SELECT id FROM bookings
        WHERE starts_at >= :window_start AND starts_at < :window_end
        """,
        {"ix_bookings_tenant_id_starts_at"},
        "starts_at",
    ),
    "call-replay": (
        "SELECT seq FROM call_events WHERE call_id = :call_id ORDER BY seq",
        {"uq_call_events_tenant_id_call_id_seq"},
        "call_id",
    ),
    "calls-in-a-day": (
        "SELECT id FROM calls WHERE started_at >= :window_start AND started_at < :window_end",
        {"ix_calls_tenant_id_started_at"},
        "started_at",
    ),
    "caller-by-phone": (
        "SELECT id FROM customers WHERE phone_e164 = :phone",
        {"uq_customers_tenant_id_phone_e164"},
        "phone_e164",
    ),
}


@pytest.fixture(scope="module")
async def tenant(app_sessions: Sessions, owner_engine: AsyncEngine) -> SeededTenant:
    """A tenant with months of bookings, calls and callers, as a busy clinic has.

    Without that history the planner has no reason to prefer one index over another, so
    the plan would depend on whatever other tests happened to leave in the table.
    """
    seeded = await seed_tenant(app_sessions)
    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                """
                INSERT INTO bookings
                    (tenant_id, staff_id, service_id, customer_id, during, status, source)
                SELECT :tenant_id, :staff_id, :service_id, :customer_id,
                       tstzrange(CAST(:base AS timestamptz) - n * interval '1 hour',
                                 CAST(:base AS timestamptz) - n * interval '1 hour'
                                     + interval '30 minutes'),
                       'confirmed', 'dashboard'
                FROM generate_series(1, :count) AS n
                """
            ),
            {
                "tenant_id": seeded.tenant_id,
                "staff_id": seeded.staff_id,
                "service_id": seeded.service_id,
                "customer_id": seeded.customer_id,
                "base": BASE_TIME,
                "count": PAST_BOOKINGS,
            },
        )
        await conn.execute(
            text(
                """
                INSERT INTO calls (tenant_id, channel, status, started_at)
                SELECT :tenant_id, :channel, :status,
                       CAST(:base AS timestamptz) - n * interval '1 hour'
                FROM generate_series(1, :count) AS n
                """
            ),
            {
                "tenant_id": seeded.tenant_id,
                "channel": CallChannel.WEBRTC.value,
                "status": CallStatus.IN_PROGRESS.value,
                "base": BASE_TIME,
                "count": PAST_CALLS,
            },
        )
        # A clinic's callers build up too. With only one, any index was as good as another.
        await conn.execute(
            text(
                """
                INSERT INTO customers (tenant_id, phone_e164)
                SELECT :tenant_id, '+1666' || lpad(n::text, 7, '0')
                FROM generate_series(1, :count) AS n
                """
            ),
            {"tenant_id": seeded.tenant_id, "count": PAST_CUSTOMERS},
        )
        await conn.execute(text("ANALYZE bookings"))
        await conn.execute(text("ANALYZE customers"))
        await conn.execute(text("ANALYZE calls"))
    return seeded


@pytest.mark.parametrize(("sql", "indexes", "bounded_column"), QUERIES.values(), ids=QUERIES.keys())
async def test_hot_queries_use_their_index_under_rls(
    sql: str, indexes: set[str], bounded_column: str, app_sessions: Sessions, tenant: SeededTenant
) -> None:
    params = {
        "call_id": tenant.call_id,
        "staff_id": tenant.staff_id,
        "lookback": WINDOW_START - MAX_BOOKING_DURATION,
        "window_start": WINDOW_START,
        "window_end": WINDOW_END,
        "phone": "+15550001111",
    }
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        plan = (await session.execute(text(f"EXPLAIN {sql}"), params)).scalars().all()

    plan_text = "\n".join(plan)
    index_conditions = [line for line in plan if "Index Cond" in line]
    assert any(index in plan_text for index in indexes), plan_text
    # Both the RLS tenant predicate and the query's own bound narrow the index scan.
    assert any("app.tenant_id" in line for line in index_conditions), plan_text
    assert any(bounded_column in line for line in index_conditions), plan_text


async def test_real_availability_statement_is_bounded_by_its_index(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """EXPLAIN what the repository actually sends, not a hand-written copy of it."""
    statement = confirmed_bookings_statement([tenant.staff_id], WINDOW_START, WINDOW_END)
    compiled = statement.compile(
        dialect=postgresql.dialect(),  # type: ignore[no-untyped-call]
        compile_kwargs={"literal_binds": True},
    )
    async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        connection = await session.connection()
        result = await connection.exec_driver_sql(f"EXPLAIN {compiled}")
        plan = [row[0] for row in result.all()]

    plan_text = "\n".join(plan)
    index_conditions = [line for line in plan if "Index Cond" in line]
    assert any("starts_at" in line for line in index_conditions), plan_text
    assert any("app.tenant_id" in line for line in index_conditions), plan_text


async def test_availability_meets_the_latency_budget(
    app_sessions: Sessions, tenant: SeededTenant
) -> None:
    """Requirement 3: the median call stays under 300ms with months of booking history."""
    service = SchedulingService
    timings = []
    for _ in range(5):
        started = time.perf_counter()
        async with tenant_transaction(app_sessions, tenant.tenant_id) as session:
            await service(session, tenant.tenant_id).availability(
                tenant.service_id, WINDOW_START.date(), days=7
            )
        timings.append(time.perf_counter() - started)

    assert statistics.median(timings) < 0.3, timings
