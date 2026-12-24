from typing import Annotated

from fastapi import APIRouter, Depends, status

from receptionist.core.deps import (
    OWNER_ONLY,
    PrincipalDep,
    SessionDep,
    SessionFactoryDep,
    SettingsDep,
    TenantSessionDep,
)
from receptionist.modules.tenancy import service
from receptionist.modules.tenancy.schemas import (
    LoginRequest,
    MeRead,
    SignupRequest,
    TenantRead,
    TenantUpdate,
    TokenResponse,
)
from receptionist.modules.tenancy.service import TenancyService

router = APIRouter(tags=["tenancy"])


def _tenancy_service(session: TenantSessionDep, principal: PrincipalDep) -> TenancyService:
    return TenancyService(session, principal.tenant_id)


TenancyServiceDep = Annotated[TenancyService, Depends(_tenancy_service)]


@router.post("/auth/login")
async def login(request: LoginRequest, session: SessionDep, settings: SettingsDep) -> TokenResponse:
    return await service.login(session, request, settings)


@router.post("/auth/signup", status_code=status.HTTP_201_CREATED)
async def signup(
    request: SignupRequest, sessions: SessionFactoryDep, settings: SettingsDep
) -> TokenResponse:
    return await service.signup(sessions, request, settings)


@router.get("/auth/me")
async def me(tenancy: TenancyServiceDep, principal: PrincipalDep) -> MeRead:
    return await tenancy.get_me(principal)


@router.get("/tenant")
async def get_tenant(tenancy: TenancyServiceDep) -> TenantRead:
    return await tenancy.get_tenant()


@router.patch("/tenant", dependencies=[OWNER_ONLY])
async def update_tenant(changes: TenantUpdate, tenancy: TenancyServiceDep) -> TenantRead:
    return await tenancy.update_tenant(changes)
