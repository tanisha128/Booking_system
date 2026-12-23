"""Clears expired slot holds across all tenants.

Expired holds already stop blocking callers, because every read checks expires_at.
This job only keeps the table small, so being late or missing a run is harmless.
"""

import logging
from typing import Any

from receptionist.modules.scheduling.service import sweep_expired_holds

logger = logging.getLogger(__name__)


async def expire_holds(ctx: dict[str, Any]) -> int:
    async with ctx["sessions"]() as session, session.begin():
        removed = await sweep_expired_holds(session)
    if removed:
        logger.info("expired slot holds removed", extra={"removed": removed})
    return removed
