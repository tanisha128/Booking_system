from fastapi import APIRouter, Request, status

from receptionist.core.deps import RedisDep, SessionFactoryDep, SettingsDep
from receptionist.modules.guest.service import start_guest_visit
from receptionist.modules.tenancy.schemas import TokenResponse

router = APIRouter(tags=["guest"])


def client_address(request: Request) -> str:
    """Who is asking. Behind the dashboard's proxy, the last forwarded address is the one the
    proxy saw itself; earlier ones are whatever the client claimed, so they don't count."""
    forwarded = request.headers.get("x-forwarded-for", "")
    hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
    if hops:
        return hops[-1]
    return request.client.host if request.client else "unknown"


@router.post("/auth/guest", status_code=status.HTTP_201_CREATED)
async def start_guest(
    request: Request, sessions: SessionFactoryDep, redis: RedisDep, settings: SettingsDep
) -> TokenResponse:
    """Explore a sample clinic of your own, full of made-up data, without signing up.

    It is deleted after GUEST_HOURS. The token signs you in as its owner.
    """
    return await start_guest_visit(sessions, redis, settings, client_address(request))
