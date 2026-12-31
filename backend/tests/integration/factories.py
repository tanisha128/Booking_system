"""Test data built through the runtime role, so seeding itself exercises RLS."""

import secrets
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from receptionist.core.db import sqlstate, tenant_transaction
from receptionist.core.idempotency import IdempotencyKey
from receptionist.modules.calls.models import (
    Call,
    CallChannel,
    CallEvent,
    CallEventType,
    Handoff,
    HandoffReason,
)
from receptionist.modules.catalog.models import Service, Staff, StaffService
from receptionist.modules.customers.models import Customer
from receptionist.modules.messaging.models import Message, MessageKind
from receptionist.modules.scheduling.models import (
    Booking,
    BookingChangeRequest,
    BookingSource,
    ChangeRequestKind,
    SlotHold,
    TimeOff,
    WorkingHours,
)
from receptionist.modules.tenancy.models import PhoneNumber, Tenant, User, UserRole

Sessions = async_sessionmaker[AsyncSession]
Action = Callable[[AsyncSession], Awaitable[object]]

# A Monday far in the future: never collides with now()-relative logic.
BASE_TIME = datetime(2030, 1, 7, 9, 0, tzinfo=UTC)


def random_e164() -> str:
    return f"+1555{secrets.randbelow(10**7):07d}"


def slot(start: datetime, minutes: int = 30) -> Range[datetime]:
    """A closed-open [start, start + minutes) range, the only shape the schema accepts."""
    return Range(start, start + timedelta(minutes=minutes), bounds="[)")


@dataclass(frozen=True)
class SeededTenant:
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    phone_number_id: uuid.UUID
    staff_id: uuid.UUID
    service_id: uuid.UUID
    customer_id: uuid.UUID
    call_id: uuid.UUID
    booking_id: uuid.UUID


async def seed_tenant(sessions: Sessions) -> SeededTenant:
    """A tenant with at least one row in every tenant-owned table."""
    tenant_id = uuid.uuid4()
    async with tenant_transaction(sessions, tenant_id) as session:
        session.add(Tenant(id=tenant_id, name=f"Clinic {tenant_id.hex[:6]}", timezone="UTC"))
        await session.flush()

        staff = Staff(tenant_id=tenant_id, display_name="Dr. Rao")
        service = Service(tenant_id=tenant_id, name="Consultation", duration_minutes=30)
        customer = Customer(tenant_id=tenant_id, phone_e164=random_e164(), name="Caller")
        phone = PhoneNumber(tenant_id=tenant_id, e164=random_e164(), label="Front desk")
        session.add_all([staff, service, customer, phone])
        await session.flush()

        call = Call(
            tenant_id=tenant_id,
            phone_number_id=phone.id,
            customer_id=customer.id,
            caller_phone=customer.phone_e164,
            channel=CallChannel.PSTN,
            next_event_seq=1,  # the seed writes event 0 itself, below
        )
        user = User(
            tenant_id=tenant_id,
            email=f"owner-{tenant_id.hex}@example.com",
            password_hash="not-a-real-hash",
            role=UserRole.OWNER,
        )
        session.add_all(
            [
                call,
                user,
                StaffService(tenant_id=tenant_id, staff_id=staff.id, service_id=service.id),
                WorkingHours(
                    tenant_id=tenant_id,
                    staff_id=staff.id,
                    weekday=1,
                    start_time=time(9),
                    end_time=time(17),
                ),
                TimeOff(tenant_id=tenant_id, staff_id=staff.id, during=slot(BASE_TIME, 24 * 60)),
            ]
        )
        await session.flush()

        booking = Booking(
            tenant_id=tenant_id,
            staff_id=staff.id,
            service_id=service.id,
            customer_id=customer.id,
            call_id=call.id,
            during=slot(BASE_TIME + timedelta(days=1)),
            source=BookingSource.AGENT,
        )
        session.add_all(
            [
                booking,
                SlotHold(
                    tenant_id=tenant_id,
                    staff_id=staff.id,
                    service_id=service.id,
                    call_id=call.id,
                    during=slot(BASE_TIME + timedelta(days=2)),
                    expires_at=datetime.now(UTC) + timedelta(minutes=2),
                ),
                CallEvent(
                    tenant_id=tenant_id,
                    call_id=call.id,
                    seq=0,
                    type=CallEventType.CALL_STARTED,
                    payload={"channel": "pstn"},
                ),
                Handoff(tenant_id=tenant_id, call_id=call.id, reason=HandoffReason.CALLER_REQUEST),
                IdempotencyKey(
                    tenant_id=tenant_id,
                    scope="booking.create",
                    key=uuid.uuid4().hex,
                    request_hash="sha256:test",
                ),
            ]
        )
        await session.flush()
        session.add_all(
            [
                BookingChangeRequest(
                    tenant_id=tenant_id,
                    booking_id=booking.id,
                    kind=ChangeRequestKind.CANCEL,
                    requested_by=user.id,
                ),
                Message(
                    tenant_id=tenant_id,
                    booking_id=booking.id,
                    kind=MessageKind.BOOKING_CONFIRMED,
                    to_phone=customer.phone_e164,
                    body="Your Consultation is booked.",
                ),
            ]
        )
        await session.flush()

    return SeededTenant(
        tenant_id=tenant_id,
        user_id=user.id,
        phone_number_id=phone.id,
        staff_id=staff.id,
        service_id=service.id,
        customer_id=customer.id,
        call_id=call.id,
        booking_id=booking.id,
    )


async def add_staff(sessions: Sessions, tenant: SeededTenant, count: int = 1) -> list[uuid.UUID]:
    """Fresh staff members, so each test owns its calendar."""
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        staff = [Staff(tenant_id=tenant.tenant_id, display_name=f"Staff {i}") for i in range(count)]
        session.add_all(staff)
        await session.flush()
        return [member.id for member in staff]


def adding(*rows: object) -> Action:
    """An action that inserts `rows` and flushes, so constraint errors surface."""

    async def action(session: AsyncSession) -> None:
        session.add_all(rows)
        await session.flush()

    return action


async def failure_sqlstate(
    sessions: Sessions, tenant_id: uuid.UUID | None, action: Action
) -> str | None:
    """Run `action` in one transaction; return the SQLSTATE it failed with, or None.

    `tenant_id=None` runs without tenant context, as a misconfigured caller would.
    """
    try:
        if tenant_id is None:
            async with sessions() as session, session.begin():
                await action(session)
        else:
            async with tenant_transaction(sessions, tenant_id) as session:
                await action(session)
    except DBAPIError as exc:
        return sqlstate(exc) or "unknown"
    return None


async def only_offered_by_new_staff(sessions: Sessions, tenant: SeededTenant) -> None:
    """Take the service from the seeded Dr. Rao, so a caller need not be asked which doctor."""
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        await session.execute(delete(StaffService).where(StaffService.staff_id == tenant.staff_id))


async def add_bookable_staff(sessions: Sessions, tenant: SeededTenant) -> uuid.UUID:
    """A new staff member who offers the tenant's service, 09:00-17:00 local, every day."""
    [staff_id] = await add_staff(sessions, tenant)
    async with tenant_transaction(sessions, tenant.tenant_id) as session:
        session.add(
            StaffService(
                tenant_id=tenant.tenant_id, staff_id=staff_id, service_id=tenant.service_id
            )
        )
        session.add_all(
            WorkingHours(
                tenant_id=tenant.tenant_id,
                staff_id=staff_id,
                weekday=weekday,
                start_time=time(9),
                end_time=time(17),
            )
            for weekday in range(1, 8)
        )
    return staff_id
