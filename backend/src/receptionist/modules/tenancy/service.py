import asyncio
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from receptionist.core.config import Settings
from receptionist.core.db import tenant_transaction
from receptionist.core.errors import InvalidCredentialsError, NotFoundError, UnauthenticatedError
from receptionist.core.security import (
    Principal,
    Role,
    create_access_token,
    hash_password,
    spend_verification_time,
    verify_password,
)
from receptionist.modules.tenancy.models import Tenant, User
from receptionist.modules.tenancy.repository import (
    TenancyRepository,
    find_login_record,
    find_tenant_by_phone_number,
)
from receptionist.modules.tenancy.schemas import (
    LoginRequest,
    MeRead,
    SignupRequest,
    TenantRead,
    TenantUpdate,
    TokenResponse,
)


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def login(session: AsyncSession, request: LoginRequest, settings: Settings) -> TokenResponse:
    """Exchange email and password for a token. Every failure looks identical to the caller."""
    record = await find_login_record(session, normalize_email(request.email))
    if record is None:
        await asyncio.to_thread(spend_verification_time, request.password)
        raise InvalidCredentialsError
    # Argon2 is deliberately slow: off the event loop so other requests keep moving.
    matches = await asyncio.to_thread(verify_password, record.password_hash, request.password)
    if not matches or not record.is_active:
        raise InvalidCredentialsError

    principal = Principal(
        user_id=record.id,
        tenant_id=record.tenant_id,
        role=Role(record.role),
        staff_id=record.staff_id,
    )
    return issue_token(principal, settings)


async def signup(
    sessions: async_sessionmaker[AsyncSession], request: SignupRequest, settings: Settings
) -> TokenResponse:
    """A new clinic and its owner, signed in at once. An email already in use is refused."""
    tenant_id = await provision_tenant(
        sessions,
        name=request.clinic_name.strip(),
        timezone=request.timezone,
        owner_email=request.email,
        owner_password=request.password,
    )
    async with sessions() as session:
        record = await find_login_record(session, normalize_email(request.email))
    assert record is not None  # noqa: S101  # it was created just above
    return issue_token(
        Principal(user_id=record.id, tenant_id=tenant_id, role=Role.OWNER, staff_id=None),
        settings,
    )


def issue_token(principal: Principal, settings: Settings) -> TokenResponse:
    return TokenResponse(
        access_token=create_access_token(principal, settings),
        expires_in=settings.jwt_ttl_minutes * 60,
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        role=principal.role,
        staff_id=principal.staff_id,
    )


async def resolve_tenant_for_number(session: AsyncSession, e164: str) -> uuid.UUID | None:
    """Which tenant owns a dialed number. Injected server-side; never supplied by the model."""
    return await find_tenant_by_phone_number(session, e164)


async def provision_tenant(
    sessions: async_sessionmaker[AsyncSession],
    *,
    name: str,
    timezone: str,
    owner_email: str,
    owner_password: str,
    guest_until: datetime | None = None,
) -> uuid.UUID:
    """Create a tenant and its first owner in one transaction (operator action, see cli.py)."""
    tenant_id = uuid.uuid4()
    password_hash = await asyncio.to_thread(hash_password, owner_password)
    async with tenant_transaction(sessions, tenant_id) as session:
        repository = TenancyRepository(session)
        await repository.add_tenant(
            Tenant(id=tenant_id, name=name, timezone=timezone, guest_until=guest_until)
        )
        await repository.add_user(
            User(
                tenant_id=tenant_id,
                email=normalize_email(owner_email),
                password_hash=password_hash,
                role=Role.OWNER,
            )
        )
    return tenant_id


async def provision_user(
    sessions: async_sessionmaker[AsyncSession],
    *,
    tenant_id: uuid.UUID,
    email: str,
    password: str,
    role: Role,
    staff_id: uuid.UUID | None = None,
) -> uuid.UUID:
    password_hash = await asyncio.to_thread(hash_password, password)
    async with tenant_transaction(sessions, tenant_id) as session:
        user = User(
            tenant_id=tenant_id,
            email=normalize_email(email),
            password_hash=password_hash,
            role=role,
            staff_id=staff_id,
        )
        await TenancyRepository(session).add_user(user)
        return user.id


async def reset_password(
    sessions: async_sessionmaker[AsyncSession], *, email: str, password: str
) -> uuid.UUID:
    """Give a user a new password (operator action, see cli.py).

    Tokens issued before the reset stay valid until they expire (JWT_TTL_MINUTES).
    """
    async with sessions() as session:
        record = await find_login_record(session, normalize_email(email))
    if record is None:
        raise NotFoundError("No user has that email.")
    password_hash = await asyncio.to_thread(hash_password, password)
    async with tenant_transaction(sessions, record.tenant_id) as session:
        user = await TenancyRepository(session).get_user(record.id)
        if user is None:
            raise NotFoundError("No user has that email.")
        user.password_hash = password_hash
    return record.id


class TenancyService:
    def __init__(self, session: AsyncSession, tenant_id: uuid.UUID) -> None:
        self._repository = TenancyRepository(session)
        self._tenant_id = tenant_id

    async def _load(self) -> Tenant:
        tenant = await self._repository.get_tenant(self._tenant_id)
        if tenant is None:
            raise NotFoundError("Tenant not found.")
        return tenant

    async def get_tenant(self) -> TenantRead:
        return TenantRead.model_validate(await self._load())

    async def get_me(self, principal: Principal) -> MeRead:
        """Who the token belongs to, and what it allows.

        The role and staff member are the token's, because every request is checked against
        those. A token can outlive its user, so a removed or disabled one is logged out here.
        """
        user = await self._repository.get_user(principal.user_id)
        if user is None or not user.is_active:
            raise UnauthenticatedError
        return MeRead(
            user_id=user.id,
            email=user.email,
            role=principal.role,
            staff_id=principal.staff_id,
            tenant=await self.get_tenant(),
        )

    async def update_tenant(self, changes: TenantUpdate) -> TenantRead:
        tenant = await self._load()
        for field, value in changes.model_dump(exclude_none=True).items():
            setattr(tenant, field, value)
        await self._repository.add_tenant(tenant)
        return TenantRead.model_validate(tenant)

    async def timezone(self) -> ZoneInfo:
        return ZoneInfo((await self._load()).timezone)

    async def is_guest(self) -> bool:
        """A visitor's sample clinic: made-up data that must never reach a real phone."""
        return (await self._load()).guest_until is not None
