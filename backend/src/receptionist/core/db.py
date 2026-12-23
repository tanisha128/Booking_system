"""Database engine, sessions, declarative base and tenant scoping."""

import importlib
import importlib.util
import pkgutil
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, Enum, ForeignKey, MetaData, Text, func, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from receptionist.core.config import Settings

# Deterministic constraint names keep Alembic autogenerate diffs stable.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# SQLSTATE codes the application reacts to.
EXCLUSION_VIOLATION = "23P01"
FOREIGN_KEY_VIOLATION = "23503"
UNIQUE_VIOLATION = "23505"
CHECK_VIOLATION = "23514"
DEADLOCK_DETECTED = "40P01"
QUERY_CANCELED = "57014"  # statement_timeout
INSUFFICIENT_PRIVILEGE = "42501"  # includes "new row violates row-level security policy"

E164_PATTERN = r"^\+[1-9][0-9]{6,14}$"
# Closed-open, finite, non-empty: [start, end). Makes back-to-back slots not overlap.
BOUNDED_RANGE_SQL = (
    "NOT isempty({col}) AND lower_inc({col}) AND NOT upper_inc({col}) "
    "AND NOT lower_inf({col}) AND NOT upper_inf({col})"
)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {  # noqa: RUF012  # SQLAlchemy reads this class attribute
        str: Text(),
        datetime: DateTime(timezone=True),
    }


class IdMixin:
    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )


class TenantMixin:
    """Tenant-owned row. Every such table also gets an RLS policy in its migration."""

    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))


class CreatedAtMixin:
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class TimestampsMixin(CreatedAtMixin):
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


def text_enum(enum_cls: type[StrEnum], name: str) -> Enum:
    """Store a StrEnum's values as TEXT-like VARCHAR guarded by a CHECK constraint.

    Preferred over native Postgres enums: adding a value is a plain migration
    that rewrites one CHECK constraint.
    """
    return Enum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=max(len(member.value) for member in enum_cls),
        values_callable=lambda members: [member.value for member in members],
    )


def create_engine(settings: Settings) -> AsyncEngine:
    """Engine for the runtime (RLS-restricted) role."""
    return create_async_engine(
        settings.app_database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_pool_max_overflow,
        pool_pre_ping=True,
        connect_args={
            "server_settings": {
                "application_name": settings.app_name,
                "statement_timeout": str(settings.db_statement_timeout_ms),
            }
        },
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # Foreign keys name other modules' tables, and those modules deliberately do not
    # import each other's models. Anything using the ORM needs them all loaded first.
    import_all_models()
    return async_sessionmaker(engine, expire_on_commit=False)


async def set_tenant_context(session: AsyncSession, tenant_id: uuid.UUID) -> None:
    """Scope the session's current transaction to one tenant for RLS policies.

    Uses set_config(..., is_local => true): the value disappears when the
    transaction ends, so it can never leak to the next request that reuses the
    pooled connection. Call it at the start of every tenant transaction.
    """
    await session.execute(
        text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
        {"tenant_id": str(tenant_id)},
    )


@asynccontextmanager
async def tenant_transaction(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID
) -> AsyncIterator[AsyncSession]:
    """One transaction scoped to `tenant_id`; commits on success, rolls back on error.

    Do not call `session.commit()` inside: the next statement would start a new
    transaction without tenant context, and RLS would then hide every row.
    """
    async with sessions() as session, session.begin():
        await set_tenant_context(session, tenant_id)
        yield session


def sqlstate(exc: DBAPIError) -> str | None:
    """SQLSTATE of the Postgres error behind a SQLAlchemy exception, e.g. '23P01'."""
    return getattr(exc.orig, "sqlstate", None)


def import_all_models() -> None:
    """Import every model module so `Base.metadata` is complete.

    Alembic autogenerate and the schema-drift test rely on this; modules are
    discovered rather than listed so a new module cannot be forgotten.
    """
    import receptionist.modules as modules_pkg  # deferred: avoids import cycles

    importlib.import_module("receptionist.core.idempotency")
    for module in pkgutil.iter_modules(modules_pkg.__path__):
        models_name = f"{modules_pkg.__name__}.{module.name}.models"
        if importlib.util.find_spec(models_name) is not None:
            importlib.import_module(models_name)
