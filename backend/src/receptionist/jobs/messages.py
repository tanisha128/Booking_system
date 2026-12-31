"""Sends queued texts and queues reminders, for every clinic.

The clinics with work to do are found through two narrow SECURITY DEFINER functions; the work
itself runs in each clinic's own transaction, under its row-level security like everything else.
One clinic's trouble (a phone that is off) never stops the others.
"""

import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from receptionist.core.db import tenant_transaction
from receptionist.integrations.messaging.base import SmsSender
from receptionist.modules.messaging.repository import (
    tenants_with_bookings_soon,
    tenants_with_messages_to_send,
)
from receptionist.modules.messaging.service import MessagingService

logger = logging.getLogger(__name__)

Sessions = async_sessionmaker[AsyncSession]


async def _each_tenant(
    sessions: Sessions,
    find: Callable[[AsyncSession], Awaitable[list[uuid.UUID]]],
    work: Callable[[MessagingService], Awaitable[int]],
) -> int:
    async with sessions() as session, session.begin():
        tenants = await find(session)
    done = 0
    for tenant_id in tenants:
        try:
            async with tenant_transaction(sessions, tenant_id) as session:
                done += await work(MessagingService(session, tenant_id))
        except Exception:
            logger.exception("text messages failed for a clinic", extra={"tenant": str(tenant_id)})
    return done


async def send_messages(ctx: dict[str, Any]) -> int:
    sender: SmsSender = ctx["sms_sender"]

    async def work(messaging: MessagingService) -> int:
        handed = await messaging.send_due(sender)
        await messaging.refresh_deliveries(sender)
        return handed

    handed = await _each_tenant(ctx["sessions"], tenants_with_messages_to_send, work)
    if handed:
        logger.info("text messages handed to the sender", extra={"count": handed})
    return handed


async def queue_reminders(ctx: dict[str, Any]) -> int:
    async def work(messaging: MessagingService) -> int:
        return await messaging.queue_reminders()

    queued = await _each_tenant(ctx["sessions"], tenants_with_bookings_soon, work)
    if queued:
        logger.info("appointment reminders queued", extra={"count": queued})
    return queued
