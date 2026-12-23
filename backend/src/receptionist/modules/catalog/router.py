import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status

from receptionist.core.deps import OWNER_ONLY, PrincipalDep, TenantSessionDep
from receptionist.modules.catalog.schemas import (
    ServiceCreate,
    ServiceRead,
    ServiceUpdate,
    StaffCreate,
    StaffRead,
    StaffServicesUpdate,
    StaffUpdate,
)
from receptionist.modules.catalog.service import CatalogService

router = APIRouter(tags=["catalog"])


def _catalog_service(session: TenantSessionDep, principal: PrincipalDep) -> CatalogService:
    return CatalogService(session, principal.tenant_id)


CatalogServiceDep = Annotated[CatalogService, Depends(_catalog_service)]


@router.get("/staff")
async def list_staff(catalog: CatalogServiceDep, principal: PrincipalDep) -> list[StaffRead]:
    """Owners and managers see everyone; a staff member sees only themselves."""
    return await catalog.list_staff(principal.staff_id if principal.own_staff_only else None)


@router.post("/staff", status_code=status.HTTP_201_CREATED, dependencies=[OWNER_ONLY])
async def create_staff(request: StaffCreate, catalog: CatalogServiceDep) -> StaffRead:
    return await catalog.create_staff(request)


@router.patch("/staff/{staff_id}", dependencies=[OWNER_ONLY])
async def update_staff(
    staff_id: uuid.UUID, changes: StaffUpdate, catalog: CatalogServiceDep
) -> StaffRead:
    return await catalog.update_staff(staff_id, changes)


@router.put("/staff/{staff_id}/services", dependencies=[OWNER_ONLY])
async def set_staff_services(
    staff_id: uuid.UUID, request: StaffServicesUpdate, catalog: CatalogServiceDep
) -> StaffRead:
    return await catalog.set_staff_services(staff_id, request.service_ids)


@router.get("/services")
async def list_services(catalog: CatalogServiceDep) -> list[ServiceRead]:
    return await catalog.list_services()


@router.post("/services", status_code=status.HTTP_201_CREATED, dependencies=[OWNER_ONLY])
async def create_service(request: ServiceCreate, catalog: CatalogServiceDep) -> ServiceRead:
    return await catalog.create_service(request)


@router.patch("/services/{service_id}", dependencies=[OWNER_ONLY])
async def update_service(
    service_id: uuid.UUID, changes: ServiceUpdate, catalog: CatalogServiceDep
) -> ServiceRead:
    return await catalog.update_service(service_id, changes)
