import uuid
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Query, Request, status

from receptionist.core.deps import OWNER_OR_MANAGER, PrincipalDep, TenantSessionDep
from receptionist.integrations.messaging.base import SmsSender
from receptionist.modules.messaging.models import MessageStatus
from receptionist.modules.messaging.schemas import CheckMessageCreate, MessageRead, SenderRead
from receptionist.modules.messaging.service import MessagingService

# Texts hold patients' phone numbers: owners and managers only, like calls.
router = APIRouter(tags=["messages"], dependencies=[OWNER_OR_MANAGER])


def _messaging(session: TenantSessionDep, principal: PrincipalDep) -> MessagingService:
    return MessagingService(session, principal.tenant_id)


def _sender(request: Request) -> SmsSender:
    return cast(SmsSender, request.app.state.sms_sender)


MessagingDep = Annotated[MessagingService, Depends(_messaging)]
SenderDep = Annotated[SmsSender, Depends(_sender)]


@router.get("/messages")
async def list_messages(
    messaging: MessagingDep,
    message_status: Annotated[MessageStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[MessageRead]:
    """Newest first."""
    return await messaging.list_messages(message_status, limit)


@router.get("/messages/sender")
async def get_sender(sender: SenderDep) -> SenderRead:
    """How texts go out, and whether the phone answers right now."""
    found = await sender.status()
    return SenderRead(
        provider=found.provider,
        sends=found.sends,
        reachable=found.reachable,
        detail=found.detail,
        battery_percent=found.battery_percent,
    )


@router.post("/messages/test", status_code=status.HTTP_201_CREATED)
async def send_test_message(request: CheckMessageCreate, messaging: MessagingDep) -> MessageRead:
    """Queue a test text, to check the phone sends. It goes out within seconds."""
    return await messaging.queue_check(request.phone)


@router.post("/messages/{message_id}/retry")
async def retry_message(message_id: uuid.UUID, messaging: MessagingDep) -> MessageRead:
    return await messaging.retry(message_id)
