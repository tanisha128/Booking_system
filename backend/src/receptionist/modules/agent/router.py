"""Try the agent as text from the dashboard, before any phone or microphone is involved.

Caller identity is what the owner or manager types in here. In production it comes from
the dialed number and caller ID (Phase 6), never from the model.
"""

import uuid
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Request

from receptionist.core.deps import (
    OWNER_OR_MANAGER,
    PrincipalDep,
    RedisDep,
    SessionFactoryDep,
    SettingsDep,
)
from receptionist.core.errors import TooManyRequestsError
from receptionist.integrations.llm.base import LLMClient
from receptionist.modules.agent.schemas import (
    AgentReply,
    CallerMessage,
    StartCallRequest,
    StartedCall,
)
from receptionist.modules.agent.service import AgentService
from receptionist.modules.guest.service import TEST_CALLS_USED_UP, allow_test_call

router = APIRouter(prefix="/agent", tags=["agent"], dependencies=[OWNER_OR_MANAGER])


def _agent_service(
    request: Request, sessions: SessionFactoryDep, principal: PrincipalDep
) -> AgentService:
    # Not TenantSessionDep: a request-long transaction would stay open while the model thinks.
    llm = cast(LLMClient, request.app.state.llm)
    return AgentService(sessions, llm, principal.tenant_id)


AgentServiceDep = Annotated[AgentService, Depends(_agent_service)]


@router.post("/calls", status_code=201)
async def start_call(
    request: StartCallRequest,
    agent: AgentServiceDep,
    sessions: SessionFactoryDep,
    redis: RedisDep,
    settings: SettingsDep,
    principal: PrincipalDep,
) -> StartedCall:
    if not await allow_test_call(sessions, redis, settings, principal.tenant_id):
        raise TooManyRequestsError(TEST_CALLS_USED_UP)
    call = await agent.start_call(request.caller_phone)
    return StartedCall(call_id=call.id)


@router.post("/calls/{call_id}/messages")
async def send_message(
    call_id: uuid.UUID, message: CallerMessage, agent: AgentServiceDep
) -> AgentReply:
    return await agent.handle_turn(call_id, message.text)


@router.post("/calls/{call_id}/end")
async def end_call(call_id: uuid.UUID, agent: AgentServiceDep) -> StartedCall:
    call = await agent.end_call(call_id)
    return StartedCall(call_id=call.id)
