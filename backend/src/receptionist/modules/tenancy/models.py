import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint, true
from sqlalchemy.orm import Mapped, mapped_column

from receptionist.core.db import (
    E164_PATTERN,
    Base,
    CreatedAtMixin,
    IdMixin,
    TenantMixin,
    text_enum,
)
from receptionist.core.security import Role

UserRole = Role


class Tenant(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "tenants"

    name: Mapped[str]
    timezone: Mapped[str]  # IANA name, e.g. "Asia/Kolkata"; working hours are local to it
    # Set only on a visitor's sample clinic, which is deleted once this time has passed.
    guest_until: Mapped[datetime | None]


class User(IdMixin, TenantMixin, CreatedAtMixin, Base):
    """Dashboard login. Callers are customers, never users."""

    __tablename__ = "users"

    # Stored lower-cased; globally unique so login can find the tenant from the email.
    email: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]
    role: Mapped[UserRole] = mapped_column(text_enum(UserRole, "user_role"))
    staff_id: Mapped[uuid.UUID | None]  # required for role=staff: whose schedule they see
    is_active: Mapped[bool] = mapped_column(server_default=true())

    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(["tenant_id", "staff_id"], ["staff.tenant_id", "staff.id"]),
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        CheckConstraint("role <> 'staff' OR staff_id IS NOT NULL", name="staff_role_has_staff"),
    )


class PhoneNumber(IdMixin, TenantMixin, CreatedAtMixin, Base):
    """A number callers dial. The dialed number identifies the tenant on inbound calls."""

    __tablename__ = "phone_numbers"

    e164: Mapped[str] = mapped_column(unique=True)
    label: Mapped[str | None]

    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        CheckConstraint(f"e164 ~ '{E164_PATTERN}'", name="e164_format"),
    )
