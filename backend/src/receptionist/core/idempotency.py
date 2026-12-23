"""Idempotency records for retried mutations (agent tool calls, webhooks).

A mutation claims (scope, key) inside its own transaction. A concurrent duplicate
blocks on the primary key until the first commits, then receives the stored
response instead of repeating the side effect. If the first one fails, its claim
rolls back with it, so a retry runs for real.
"""

import hashlib
import json
import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from receptionist.core.db import Base, CreatedAtMixin
from receptionist.core.errors import IdempotencyKeyReusedError


class IdempotencyKey(CreatedAtMixin, Base):
    __tablename__ = "idempotency_keys"

    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    scope: Mapped[str] = mapped_column(primary_key=True)  # e.g. "booking.create"
    key: Mapped[str] = mapped_column(primary_key=True)
    # Hash of the request body: the same key with a different body is a client bug.
    request_hash: Mapped[str]
    response: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    __table_args__ = (CheckConstraint("length(key) BETWEEN 1 AND 255", name="key_length"),)


def request_fingerprint(request: Mapping[str, Any]) -> str:
    canonical = json.dumps(request, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


async def claim_key(
    session: AsyncSession, tenant_id: uuid.UUID, scope: str, key: str, request_hash: str
) -> dict[str, Any] | None:
    """Claim a key. Returns None if it is new, or the stored response of the earlier call."""
    claimed = await session.scalar(
        insert(IdempotencyKey)
        .values(tenant_id=tenant_id, scope=scope, key=key, request_hash=request_hash)
        .on_conflict_do_nothing()
        .returning(IdempotencyKey.key)
    )
    if claimed is not None:
        return None
    existing = (
        await session.execute(
            select(IdempotencyKey.request_hash, IdempotencyKey.response).where(
                IdempotencyKey.tenant_id == tenant_id,
                IdempotencyKey.scope == scope,
                IdempotencyKey.key == key,
            )
        )
    ).one()
    if existing.request_hash != request_hash or existing.response is None:
        raise IdempotencyKeyReusedError
    return dict(existing.response)


async def store_response(
    session: AsyncSession, tenant_id: uuid.UUID, scope: str, key: str, response: dict[str, Any]
) -> None:
    await session.execute(
        update(IdempotencyKey)
        .where(
            IdempotencyKey.tenant_id == tenant_id,
            IdempotencyKey.scope == scope,
            IdempotencyKey.key == key,
        )
        .values(response=response)
    )
