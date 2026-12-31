import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from receptionist.modules.messaging.models import Message, MessageStatus

# Bookings whose reminder is due: confirmed, starting within the next day, set to that time more
# than a day before it (later ones got the time in their confirmation moments ago), and not
# reminded about that time yet. Reads the scheduling module's table, as the overview reads calls.
_DUE_REMINDERS = text(
    """
    SELECT b.id, b.starts_at, b.customer_id, b.service_id, b.staff_id, b.customer_name
    FROM bookings b
    WHERE b.status = 'confirmed'
      AND b.starts_at > CAST(:now AS timestamptz)
      AND b.starts_at <= CAST(:now AS timestamptz) + interval '1 day'
      AND b.updated_at <= b.starts_at - interval '1 day'
      AND NOT EXISTS (
          SELECT 1 FROM messages m
          WHERE m.tenant_id = b.tenant_id AND m.booking_id = b.id
            AND m.kind = 'reminder' AND m.appointment_at = b.starts_at)
    ORDER BY b.starts_at
    LIMIT :limit
    """
)


@dataclass(frozen=True)
class DueReminder:
    id: uuid.UUID
    start: datetime
    customer_id: uuid.UUID
    service_id: uuid.UUID
    staff_id: uuid.UUID
    customer_name: str | None


async def tenants_with_messages_to_send(session: AsyncSession) -> list[uuid.UUID]:
    """Runs without tenant context, through a SECURITY DEFINER function."""
    rows = await session.scalars(text("SELECT tenants_with_messages_to_send()"))
    return list(rows)


async def tenants_with_bookings_soon(session: AsyncSession) -> list[uuid.UUID]:
    """Runs without tenant context, through a SECURITY DEFINER function."""
    rows = await session.scalars(text("SELECT tenants_with_bookings_soon()"))
    return list(rows)


class MessagingRepository:
    def __init__(self, session: AsyncSession, tenant_id: uuid.UUID) -> None:
        self._session = session
        self._tenant_id = tenant_id

    async def add(self, message: Message) -> None:
        self._session.add(message)
        await self._session.flush()
        await self._session.refresh(message)

    async def save(self, message: Message) -> None:
        await self._session.flush()
        await self._session.refresh(message)

    async def lock(self, message_id: uuid.UUID) -> Message | None:
        found: Message | None = await self._session.scalar(
            select(Message).where(Message.id == message_id).with_for_update()
        )
        return found

    async def list_messages(self, status: MessageStatus | None, limit: int) -> Sequence[Message]:
        query = select(Message).order_by(Message.created_at.desc(), Message.id).limit(limit)
        if status is not None:
            query = query.where(Message.status == status)
        return (await self._session.scalars(query)).all()

    async def due_for_sending(self, now: datetime, limit: int) -> Sequence[Message]:
        """Locked, and skipped by any other worker run that is already sending them."""
        query = (
            select(Message)
            .where(Message.status == MessageStatus.QUEUED, Message.send_after <= now)
            .order_by(Message.send_after, Message.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return (await self._session.scalars(query)).all()

    async def awaiting_delivery(self, since: datetime, limit: int) -> Sequence[Message]:
        query = (
            select(Message)
            .where(
                Message.status == MessageStatus.SENDING,
                Message.provider_message_id.is_not(None),
                Message.updated_at > since,
            )
            .order_by(Message.updated_at, Message.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return (await self._session.scalars(query)).all()

    async def due_reminders(self, now: datetime, limit: int) -> list[DueReminder]:
        rows = await self._session.execute(_DUE_REMINDERS, {"now": now, "limit": limit})
        return [
            DueReminder(
                id=row.id,
                start=row.starts_at,
                customer_id=row.customer_id,
                service_id=row.service_id,
                staff_id=row.staff_id,
                customer_name=row.customer_name,
            )
            for row in rows
        ]
