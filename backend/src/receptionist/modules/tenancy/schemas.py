import uuid
from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, Field

from receptionist.core.schemas import RequestModel, ResponseModel
from receptionist.core.security import Role


def _valid_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown IANA time zone: {value}") from exc
    return value


TimeZoneName = Annotated[str, AfterValidator(_valid_timezone)]


class TenantRead(ResponseModel):
    id: uuid.UUID
    name: str
    timezone: str
    guest_until: datetime | None  # a visitor's sample clinic, deleted at this time


class MeRead(ResponseModel):
    """Who is logged in, so the dashboard can show the right pages after a refresh."""

    user_id: uuid.UUID
    email: str
    role: Role
    staff_id: uuid.UUID | None
    tenant: TenantRead


class TenantUpdate(RequestModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    timezone: TimeZoneName | None = None


# The same rule as the operator command: long beats clever.
MIN_PASSWORD_LENGTH = 12


class SignupRequest(RequestModel):
    """A clinic signing itself up: it gets its own space and becomes its first owner."""

    clinic_name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=1024)
    timezone: TimeZoneName = "Asia/Kolkata"


class LoginRequest(RequestModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=1024)


class TokenResponse(ResponseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105  # OAuth2 token type, not a secret
    expires_in: int  # seconds
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: Role
    staff_id: uuid.UUID | None
