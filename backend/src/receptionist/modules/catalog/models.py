import uuid

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from receptionist.core.db import Base, CreatedAtMixin, IdMixin, TenantMixin


class Staff(IdMixin, TenantMixin, CreatedAtMixin, Base):
    """A bookable person. Never double-booked: see bookings' exclusion constraint."""

    __tablename__ = "staff"

    display_name: Mapped[str]
    is_active: Mapped[bool] = mapped_column(server_default=true())

    __table_args__ = (UniqueConstraint("tenant_id", "id"),)


class Service(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "services"

    name: Mapped[str]
    duration_minutes: Mapped[int]
    is_active: Mapped[bool] = mapped_column(server_default=true())

    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "name"),
        CheckConstraint("duration_minutes BETWEEN 1 AND 720", name="duration_range"),
    )


class StaffService(Base):
    """Which staff member performs which service."""

    __tablename__ = "staff_services"

    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    staff_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    service_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "staff_id"], ["staff.tenant_id", "staff.id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "service_id"], ["services.tenant_id", "services.id"], ondelete="CASCADE"
        ),
        Index(None, "tenant_id", "service_id"),
    )
