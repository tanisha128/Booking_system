"""Operational jobs that are not tied to a business module."""

from typing import Any


async def ping(_ctx: dict[str, Any]) -> str:
    """Round-trip probe: enqueue it to prove the API -> Redis -> worker path works."""
    return "pong"
