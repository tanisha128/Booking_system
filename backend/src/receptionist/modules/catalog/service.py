import uuid
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from receptionist.core.errors import NotFoundError, ServiceNotOfferedError
from receptionist.modules.catalog.models import Service, Staff
from receptionist.modules.catalog.repository import CatalogRepository
from receptionist.modules.catalog.schemas import (
    ServiceCreate,
    ServiceRead,
    ServiceUpdate,
    StaffCreate,
    StaffRead,
    StaffUpdate,
)

_STAFF_NOT_FOUND = "Staff member not found."
_SERVICE_NOT_FOUND = "Service not found."


class CatalogService:
    def __init__(self, session: AsyncSession, tenant_id: uuid.UUID) -> None:
        self._repository = CatalogRepository(session, tenant_id)
        self._tenant_id = tenant_id

    # --- Staff ---------------------------------------------------------------

    async def _load_staff(self, staff_id: uuid.UUID) -> Staff:
        staff = await self._repository.get_staff(staff_id)
        if staff is None:
            raise NotFoundError(_STAFF_NOT_FOUND)
        return staff

    async def _staff_read(self, staff: Sequence[Staff]) -> list[StaffRead]:
        services = await self._repository.service_ids_by_staff([member.id for member in staff])
        return [
            StaffRead(
                id=member.id,
                display_name=member.display_name,
                is_active=member.is_active,
                service_ids=services.get(member.id, []),
            )
            for member in staff
        ]

    async def names(self, service_id: uuid.UUID, staff_id: uuid.UUID) -> tuple[str, str]:
        """A service's and a staff member's names, even if either is no longer active."""
        service = await self._load_service(service_id)
        staff = await self._load_staff(staff_id)
        return service.name, staff.display_name

    async def list_staff(self, only_staff_id: uuid.UUID | None = None) -> list[StaffRead]:
        return await self._staff_read(await self._repository.list_staff(only_staff_id))

    async def create_staff(self, request: StaffCreate) -> StaffRead:
        staff = Staff(tenant_id=self._tenant_id, display_name=request.display_name)
        await self._repository.save(staff)
        return (await self._staff_read([staff]))[0]

    async def update_staff(self, staff_id: uuid.UUID, changes: StaffUpdate) -> StaffRead:
        staff = await self._load_staff(staff_id)
        for field, value in changes.model_dump(exclude_none=True).items():
            setattr(staff, field, value)
        await self._repository.save(staff)
        return (await self._staff_read([staff]))[0]

    async def ensure_staff_exists(self, staff_id: uuid.UUID) -> None:
        await self._load_staff(staff_id)

    async def set_staff_services(
        self, staff_id: uuid.UUID, service_ids: Sequence[uuid.UUID]
    ) -> StaffRead:
        staff = await self._load_staff(staff_id)
        wanted = set(service_ids)
        if wanted - await self._repository.existing_service_ids(wanted):
            raise NotFoundError(_SERVICE_NOT_FOUND)
        await self._repository.replace_staff_services(staff_id, wanted)
        return (await self._staff_read([staff]))[0]

    # --- Services ------------------------------------------------------------

    async def _load_service(self, service_id: uuid.UUID) -> Service:
        service = await self._repository.get_service(service_id)
        if service is None:
            raise NotFoundError(_SERVICE_NOT_FOUND)
        return service

    async def list_services(self) -> list[ServiceRead]:
        services = await self._repository.list_services()
        return [ServiceRead.model_validate(service) for service in services]

    async def create_service(self, request: ServiceCreate) -> ServiceRead:
        service = Service(
            tenant_id=self._tenant_id,
            name=request.name,
            duration_minutes=request.duration_minutes,
        )
        await self._repository.save(service)
        return ServiceRead.model_validate(service)

    async def update_service(self, service_id: uuid.UUID, changes: ServiceUpdate) -> ServiceRead:
        service = await self._load_service(service_id)
        for field, value in changes.model_dump(exclude_none=True).items():
            setattr(service, field, value)
        await self._repository.save(service)
        return ServiceRead.model_validate(service)

    # --- What other modules need for booking ---------------------------------

    async def get_bookable_service(self, service_id: uuid.UUID) -> ServiceRead:
        service = await self._load_service(service_id)
        if not service.is_active:
            raise NotFoundError(_SERVICE_NOT_FOUND)
        return ServiceRead.model_validate(service)

    async def staff_offering(
        self, service_id: uuid.UUID, staff_id: uuid.UUID | None = None
    ) -> Sequence[uuid.UUID]:
        """Active staff who perform the service, optionally narrowed to one person."""
        return await self._repository.active_staff_offering(service_id, staff_id)

    async def ensure_staff_offers(self, staff_id: uuid.UUID, service_id: uuid.UUID) -> None:
        staff = await self._load_staff(staff_id)
        if not staff.is_active or not await self.staff_offering(service_id, staff_id):
            raise ServiceNotOfferedError
