"""Guest visits: a sample clinic of one's own, without signing up.

A visitor gets a fresh clinic full of made-up data and is signed in as its owner. It is deleted
GUEST_HOURS later. Limits keep the feature from being used to fill the database (clinics per
address per hour, and alive at once) or to use up the AI allowance that test calls share with
real clinics (test calls per day, across every guest together).
"""

import secrets
import uuid
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from receptionist.core.config import Settings
from receptionist.core.db import tenant_transaction
from receptionist.core.errors import NotFoundError, TooManyRequestsError
from receptionist.core.security import Principal, Role
from receptionist.modules.guest.sample import (
    SAMPLE_CLINIC_NAME,
    SAMPLE_TIMEZONE,
    SampleClinicBuilder,
)
from receptionist.modules.tenancy.repository import (
    count_live_guest_tenants,
    delete_expired_guest_tenants,
    find_login_record,
)
from receptionist.modules.tenancy.schemas import TokenResponse
from receptionist.modules.tenancy.service import TenancyService, issue_token, provision_tenant

GUEST_EMAIL_DOMAIN = "guest.invalid"  # reserved: it can never be someone's real address

TOO_MANY_VISITS = "You've started several guest visits in the last hour. Try again later."
DEMO_FULL = "The demo has too many visitors right now. Try again in a little while."
TEST_CALLS_USED_UP = (
    "Guest test calls are used up for today. Sign up to make your own clinic and call it."
)


def _hour_key(address: str, now: datetime) -> str:
    return f"guest:visits:{address}:{now:%Y%m%d%H}"


def _day_key(now: datetime) -> str:
    return f"guest:test-calls:{now:%Y%m%d}"


async def _count(redis: Redis, key: str, ttl: timedelta) -> int:
    """Add one to a counter that forgets itself after `ttl`, and return the new count."""
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, ttl, nx=True)
        count, _ = await pipe.execute()
    return int(count)


async def start_guest_visit(
    sessions: async_sessionmaker[AsyncSession],
    redis: Redis,
    settings: Settings,
    address: str,
    now: datetime | None = None,
) -> TokenResponse:
    """A new sample clinic, filled in, with its owner signed in."""
    if not settings.guest_mode:
        raise NotFoundError("Guest visits are switched off.")
    moment = now or datetime.now(UTC)
    visits = await _count(redis, _hour_key(address, moment), timedelta(hours=1))
    if visits > settings.guest_clinics_per_ip_per_hour:
        raise TooManyRequestsError(TOO_MANY_VISITS)
    async with sessions() as session, session.begin():
        alive = await count_live_guest_tenants(session)
    if alive >= settings.guest_clinics_max:
        raise TooManyRequestsError(DEMO_FULL)

    email = f"guest-{uuid.uuid4().hex[:16]}@{GUEST_EMAIL_DOMAIN}"
    tenant_id = await provision_tenant(
        sessions,
        name=SAMPLE_CLINIC_NAME,
        timezone=SAMPLE_TIMEZONE,
        owner_email=email,
        # Nobody ever types it: the visit is the token. It only has to be unguessable.
        owner_password=secrets.token_urlsafe(32),
        guest_until=moment + timedelta(hours=settings.guest_hours),
    )
    async with sessions() as session:
        record = await find_login_record(session, email)
    assert record is not None  # noqa: S101  # it was created just above
    async with tenant_transaction(sessions, tenant_id) as session:
        await SampleClinicBuilder(session, tenant_id, record.id, lambda: moment).build()
    return issue_token(
        Principal(user_id=record.id, tenant_id=tenant_id, role=Role.OWNER, staff_id=None),
        settings,
    )


async def allow_test_call(
    sessions: async_sessionmaker[AsyncSession],
    redis: Redis,
    settings: Settings,
    tenant_id: uuid.UUID,
    now: datetime | None = None,
) -> bool:
    """Real clinics call as often as they like; guests share a small allowance per day."""
    async with tenant_transaction(sessions, tenant_id) as session:
        guest = await TenancyService(session, tenant_id).is_guest()
    if not guest:
        return True
    moment = now or datetime.now(UTC)
    used = await _count(redis, _day_key(moment), timedelta(days=2))
    return used <= settings.guest_test_calls_per_day


async def remove_expired_guest_clinics(sessions: async_sessionmaker[AsyncSession]) -> int:
    async with sessions() as session, session.begin():
        return await delete_expired_guest_tenants(session)
