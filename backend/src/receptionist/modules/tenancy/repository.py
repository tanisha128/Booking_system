import uuid
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from receptionist.core.db import UNIQUE_VIOLATION, sqlstate
from receptionist.core.errors import ConflictError
from receptionist.modules.tenancy.models import PhoneNumber, Tenant, User


@dataclass(frozen=True)
class LoginRecord:
    id: uuid.UUID
    tenant_id: uuid.UUID
    password_hash: str
    role: str
    staff_id: uuid.UUID | None
    is_active: bool


async def find_login_record(session: AsyncSession, email: str) -> LoginRecord | None:
    """Pre-tenant lookup: works without tenant context via a SECURITY DEFINER function."""
    row = (
        await session.execute(text("SELECT * FROM auth_find_user(:email)"), {"email": email})
    ).first()
    return LoginRecord(*row) if row else None


async def count_live_guest_tenants(session: AsyncSession) -> int:
    """Sample clinics not yet expired, across all visitors (a SECURITY DEFINER function)."""
    count: int | None = await session.scalar(text("SELECT live_guest_tenants()"))
    return count or 0


async def delete_expired_guest_tenants(session: AsyncSession) -> int:
    """Remove sample clinics whose time is up, with everything in them. Never a real one."""
    removed: int | None = await session.scalar(text("SELECT delete_expired_guest_tenants()"))
    return removed or 0


async def find_tenant_by_phone_number(session: AsyncSession, e164: str) -> uuid.UUID | None:
    """Pre-tenant lookup for inbound calls: the dialed number identifies the tenant."""
    tenant_id: uuid.UUID | None = await session.scalar(
        text("SELECT resolve_tenant_by_phone_number(:e164)"), {"e164": e164}
    )
    return tenant_id


class TenancyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_tenant(self, tenant_id: uuid.UUID) -> Tenant | None:
        tenant: Tenant | None = await self._session.scalar(
            select(Tenant).where(Tenant.id == tenant_id)
        )
        return tenant

    async def get_user(self, user_id: uuid.UUID) -> User | None:
        user: User | None = await self._session.scalar(select(User).where(User.id == user_id))
        return user

    async def add_tenant(self, tenant: Tenant) -> None:
        self._session.add(tenant)
        await self._session.flush()

    async def add_user(self, user: User) -> None:
        self._session.add(user)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            if sqlstate(exc) == UNIQUE_VIOLATION:
                raise ConflictError("That email is already registered.") from exc
            raise

    async def add_phone_number(self, phone_number: PhoneNumber) -> None:
        self._session.add(phone_number)
        await self._session.flush()
