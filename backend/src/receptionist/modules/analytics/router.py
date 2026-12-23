from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime

from receptionist.core.deps import OWNER_OR_MANAGER, PrincipalDep, TenantSessionDep
from receptionist.modules.analytics.schemas import SummaryRead
from receptionist.modules.analytics.service import AnalyticsService

router = APIRouter(prefix="/analytics", tags=["analytics"], dependencies=[OWNER_OR_MANAGER])


def _analytics_service(session: TenantSessionDep, principal: PrincipalDep) -> AnalyticsService:
    return AnalyticsService(session, principal.tenant_id)


AnalyticsServiceDep = Annotated[AnalyticsService, Depends(_analytics_service)]


@router.get("/summary")
async def summary(
    analytics: AnalyticsServiceDep, start: AwareDatetime, end: AwareDatetime
) -> SummaryRead:
    """Calls started in [start, end), counted by the clinic's own calendar days."""
    return await analytics.summary(start, end)
