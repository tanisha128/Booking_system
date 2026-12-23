"""FastAPI dependencies for shared infrastructure, authentication and tenant scoping."""

from collections.abc import AsyncIterator, Callable
from typing import Annotated, cast

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from receptionist.core.config import Settings
from receptionist.core.db import tenant_transaction
from receptionist.core.errors import ForbiddenError, UnauthenticatedError
from receptionist.core.security import Principal, Role, decode_access_token

_bearer = HTTPBearer(auto_error=False)


def _session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    return cast(async_sessionmaker[AsyncSession], request.app.state.session_factory)


def get_settings_dep(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """A session with no tenant context: RLS hides all tenant data from it."""
    async with _session_factory(request)() as session:
        yield session


def get_redis(request: Request) -> Redis:
    return cast(Redis, request.app.state.redis)


def get_principal(
    settings: Annotated[Settings, Depends(get_settings_dep)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    if credentials is None:
        raise UnauthenticatedError
    return decode_access_token(credentials.credentials, settings)


PrincipalDep = Annotated[Principal, Depends(get_principal)]


def require_roles(*roles: Role) -> Callable[[Principal], Principal]:
    def check(principal: PrincipalDep) -> Principal:
        if principal.role not in roles:
            raise ForbiddenError
        return principal

    return check


async def get_tenant_session(
    request: Request, principal: PrincipalDep
) -> AsyncIterator[AsyncSession]:
    """One transaction per request, scoped to the token's tenant."""
    async with tenant_transaction(_session_factory(request), principal.tenant_id) as session:
        yield session


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
SessionFactoryDep = Annotated[async_sessionmaker[AsyncSession], Depends(_session_factory)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
RedisDep = Annotated[Redis, Depends(get_redis)]
# scope="function" commits before the response is sent. The default scope commits
# afterwards, which could tell a caller "booked" and then fail to save it.
TenantSessionDep = Annotated[AsyncSession, Depends(get_tenant_session, scope="function")]

OWNER_ONLY = Depends(require_roles(Role.OWNER))
OWNER_OR_MANAGER = Depends(require_roles(Role.OWNER, Role.MANAGER))
STAFF_ONLY = Depends(require_roles(Role.STAFF))
