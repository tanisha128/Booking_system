import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime

from receptionist.core.deps import OWNER_OR_MANAGER, PrincipalDep, TenantSessionDep
from receptionist.modules.calls.models import HandoffStatus
from receptionist.modules.calls.schemas import (
    CallEventRead,
    CallListItem,
    CallRead,
    HandoffRead,
    HandoffResolve,
)
from receptionist.modules.calls.service import CallService, HandoffService

# Calls hold caller details: owners and managers only. Staff see their own schedule.
router = APIRouter(tags=["calls"], dependencies=[OWNER_OR_MANAGER])


def _call_service(session: TenantSessionDep, principal: PrincipalDep) -> CallService:
    return CallService(session, principal.tenant_id)


def _handoff_service(session: TenantSessionDep, principal: PrincipalDep) -> HandoffService:
    return HandoffService(session, principal.tenant_id)


CallServiceDep = Annotated[CallService, Depends(_call_service)]
HandoffServiceDep = Annotated[HandoffService, Depends(_handoff_service)]


@router.get("/calls")
async def list_calls(
    calls: CallServiceDep,
    start: AwareDatetime,
    end: AwareDatetime,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[CallListItem]:
    return await calls.list_calls(start, end, limit)


@router.get("/calls/{call_id}")
async def get_call(call_id: uuid.UUID, calls: CallServiceDep) -> CallRead:
    return await calls.get_call(call_id)


@router.get("/calls/{call_id}/events")
async def list_call_events(call_id: uuid.UUID, calls: CallServiceDep) -> list[CallEventRead]:
    return await calls.list_events(call_id)


@router.get("/handoffs")
async def list_handoffs(
    handoffs: HandoffServiceDep,
    handoff_status: Annotated[HandoffStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[HandoffRead]:
    return await handoffs.list_handoffs(handoff_status, limit)


@router.post("/handoffs/{handoff_id}/claim")
async def claim_handoff(
    handoff_id: uuid.UUID, handoffs: HandoffServiceDep, principal: PrincipalDep
) -> HandoffRead:
    return await handoffs.claim(handoff_id, principal.user_id)


@router.post("/handoffs/{handoff_id}/resolve")
async def resolve_handoff(
    handoff_id: uuid.UUID,
    request: HandoffResolve,
    handoffs: HandoffServiceDep,
    principal: PrincipalDep,
) -> HandoffRead:
    return await handoffs.resolve(handoff_id, principal.user_id, request.notes)
