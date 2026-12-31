"""Deletes guest visitors' sample clinics once their time is up."""

import logging
from typing import Any

from receptionist.modules.guest.service import remove_expired_guest_clinics

logger = logging.getLogger(__name__)


async def remove_guest_clinics(ctx: dict[str, Any]) -> int:
    removed = await remove_expired_guest_clinics(ctx["sessions"])
    if removed:
        logger.info("expired sample clinics removed", extra={"count": removed})
    return removed
