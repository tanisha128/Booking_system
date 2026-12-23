import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from receptionist.modules.customers.models import Customer


class CustomerRepository:
    def __init__(self, session: AsyncSession, tenant_id: uuid.UUID) -> None:
        self._session = session
        self._tenant_id = tenant_id

    async def upsert_by_phone(self, phone: str, name: str | None) -> Customer:
        """Atomic: two simultaneous calls for one phone number yield one customer."""
        statement = insert(Customer).values(tenant_id=self._tenant_id, phone_e164=phone, name=name)
        upsert = statement.on_conflict_do_update(
            index_elements=[Customer.tenant_id, Customer.phone_e164],
            # A new name wins; an absent one never erases what we already know.
            set_={
                "name": func.coalesce(statement.excluded.name, Customer.name),
                "updated_at": func.now(),
            },
        ).returning(Customer)
        customer: Customer = (await self._session.scalars(upsert)).one()
        return customer

    async def get_many(self, customer_ids: list[uuid.UUID]) -> list[Customer]:
        if not customer_ids:
            return []
        rows = await self._session.scalars(select(Customer).where(Customer.id.in_(customer_ids)))
        return list(rows.all())

    async def get(self, customer_id: uuid.UUID) -> Customer | None:
        customer: Customer | None = await self._session.scalar(
            select(Customer).where(Customer.id == customer_id)
        )
        return customer
