import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from receptionist.core.errors import NotFoundError
from receptionist.modules.customers.repository import CustomerRepository
from receptionist.modules.customers.schemas import CustomerInput, CustomerRead


class CustomerService:
    def __init__(self, session: AsyncSession, tenant_id: uuid.UUID) -> None:
        self._repository = CustomerRepository(session, tenant_id)

    async def get_or_create(self, customer: CustomerInput) -> CustomerRead:
        row = await self._repository.upsert_by_phone(customer.phone, customer.name)
        return CustomerRead.model_validate(row)

    async def get_many(self, customer_ids: list[uuid.UUID]) -> dict[uuid.UUID, CustomerRead]:
        """One query for a whole list, rather than one per booking."""
        rows = await self._repository.get_many(list(dict.fromkeys(customer_ids)))
        return {row.id: CustomerRead.model_validate(row) for row in rows}

    async def get(self, customer_id: uuid.UUID) -> CustomerRead:
        row = await self._repository.get(customer_id)
        if row is None:
            raise NotFoundError("Customer not found.")
        return CustomerRead.model_validate(row)
