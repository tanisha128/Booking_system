"""Liveness and readiness probes (unversioned, unauthenticated)."""

import asyncio
import logging
from collections.abc import Awaitable

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

from receptionist.core.deps import RedisDep, SessionDep

_CHECK_TIMEOUT_SECONDS = 1.0

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/healthz")
async def liveness() -> dict[str, str]:
    """The process is up. Deliberately checks no dependencies."""
    return {"status": "ok"}


@router.get("/readyz")
async def readiness(session: SessionDep, redis: RedisDep) -> JSONResponse:
    """Ready to serve traffic: Postgres and Redis both answer within the timeout."""
    checks = {
        "database": await _probe("database", session.execute(text("SELECT 1"))),
        "redis": await _probe("redis", redis.ping()),
    }
    ready = all(status == "ok" for status in checks.values())
    return JSONResponse(
        {"status": "ok" if ready else "unavailable", "checks": checks},
        status_code=200 if ready else 503,
    )


async def _probe(name: str, check: Awaitable[object]) -> str:
    try:
        async with asyncio.timeout(_CHECK_TIMEOUT_SECONDS):
            await check
    except Exception:
        logger.warning("readiness check failed", extra={"check": name}, exc_info=True)
        return "failed"
    return "ok"
