import uuid
from collections import defaultdict
from collections.abc import Collection, Sequence

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from receptionist.core.db import UNIQUE_VIOLATION, sqlstate
from receptionist.core.errors import ConflictError
from receptionist.modules.catalog.models import Service, Staff, StaffService


class CatalogRepository:
    """All queries run under RLS, so they only ever see the current tenant's rows."""

    def __init__(self, session: AsyncSession, tenant_id: uuid.UUID) -> None:
        self._session = session
        self._tenant_id = tenant_id

    async def _flush(self) -> None:
        try:
            await self._session.flush()
        except IntegrityError as exc:
            if sqlstate(exc) == UNIQUE_VIOLATION:
                raise ConflictError("A service with that name already exists.") from exc
            raise

    async def save(self, row: Staff | Service) -> None:
        self._session.add(row)
        await self._flush()

    async def list_staff(self, staff_id: uuid.UUID | None = None) -> Sequence[Staff]:
        statement = select(Staff).order_by(Staff.display_name, Staff.id)
        if staff_id is not None:
            statement = statement.where(Staff.id == staff_id)
        return (await self._session.scalars(statement)).all()

    async def get_staff(self, staff_id: uuid.UUID) -> Staff | None:
        staff: Staff | None = await self._session.scalar(select(Staff).where(Staff.id == staff_id))
        return staff

    async def list_services(self) -> Sequence[Service]:
        statement = select(Service).order_by(Service.name)
        return (await self._session.scalars(statement)).all()

    async def get_service(self, service_id: uuid.UUID) -> Service | None:
        service: Service | None = await self._session.scalar(
            select(Service).where(Service.id == service_id)
        )
        return service

    async def existing_service_ids(self, service_ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
        rows = await self._session.scalars(select(Service.id).where(Service.id.in_(service_ids)))
        return set(rows.all())

    async def service_ids_by_staff(
        self, staff_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, list[uuid.UUID]]:
        rows = await self._session.execute(
            select(StaffService.staff_id, StaffService.service_id).where(
                StaffService.staff_id.in_(staff_ids)
            )
        )
        grouped: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
        for staff_id, service_id in rows.all():
            grouped[staff_id].append(service_id)
        return grouped

    async def replace_staff_services(
        self, staff_id: uuid.UUID, service_ids: Collection[uuid.UUID]
    ) -> None:
        await self._session.execute(delete(StaffService).where(StaffService.staff_id == staff_id))
        self._session.add_all(
            StaffService(tenant_id=self._tenant_id, staff_id=staff_id, service_id=service_id)
            for service_id in service_ids
        )
        await self._flush()

    async def active_staff_offering(
        self, service_id: uuid.UUID, staff_id: uuid.UUID | None = None
    ) -> Sequence[uuid.UUID]:
        statement = (
            select(Staff.id)
            .join(StaffService, StaffService.staff_id == Staff.id)
            .where(StaffService.service_id == service_id, Staff.is_active)
        )
        if staff_id is not None:
            statement = statement.where(Staff.id == staff_id)
        return (await self._session.scalars(statement)).all()
