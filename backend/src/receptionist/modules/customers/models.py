from sqlalchemy import CheckConstraint, UniqueConstraint
from sqlalchemy.orm import Mapped

from receptionist.core.db import E164_PATTERN, Base, IdMixin, TenantMixin, TimestampsMixin


class Customer(IdMixin, TenantMixin, TimestampsMixin, Base):
    """A caller. Identified by phone number, unique within a tenant."""

    __tablename__ = "customers"

    phone_e164: Mapped[str]
    name: Mapped[str | None]

    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "phone_e164"),
        CheckConstraint(f"phone_e164 ~ '{E164_PATTERN}'", name="phone_e164_format"),
    )
