"""Password hashing, JWT access tokens and the authenticated principal.

The token is the only source of tenant identity for the REST API: the tenant is
never read from a URL or a request body.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from functools import lru_cache

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from receptionist.core.config import Settings
from receptionist.core.errors import ForbiddenError, UnauthenticatedError

_ALGORITHM = "HS256"
_hasher = PasswordHasher()


class Role(StrEnum):
    OWNER = "owner"  # everything
    MANAGER = "manager"  # bookings, calls, handoffs
    STAFF = "staff"  # own schedule only


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: Role
    staff_id: uuid.UUID | None = None

    @property
    def own_staff_only(self) -> bool:
        return self.role is Role.STAFF

    def ensure_can_view_staff(self, staff_id: uuid.UUID) -> None:
        if self.own_staff_only and staff_id != self.staff_id:
            raise ForbiddenError("You can only view your own schedule.")

    def visible_staff(self, requested: uuid.UUID | None) -> uuid.UUID | None:
        """The staff filter a query must use: staff members are pinned to themselves."""
        if not self.own_staff_only:
            return requested
        if requested is not None:
            self.ensure_can_view_staff(requested)
        return self.staff_id


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


@lru_cache
def _dummy_hash() -> str:
    return hash_password("no-such-user")


def spend_verification_time(password: str) -> None:
    """Do a real hash check for an unknown email, so timing does not reveal who has an account."""
    verify_password(_dummy_hash(), password)


def create_access_token(
    principal: Principal, settings: Settings, now: datetime | None = None
) -> str:
    issued_at = now or datetime.now(UTC)
    claims = {
        "sub": str(principal.user_id),
        "tenant_id": str(principal.tenant_id),
        "role": principal.role.value,
        "staff_id": str(principal.staff_id) if principal.staff_id else None,
        "iat": issued_at,
        "exp": issued_at + timedelta(minutes=settings.jwt_ttl_minutes),
    }
    return jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm=_ALGORITHM)


def decode_access_token(token: str, settings: Settings) -> Principal:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[_ALGORITHM],
            options={"require": ["sub", "exp", "iat", "tenant_id", "role"]},
        )
        staff_id = claims.get("staff_id")
        return Principal(
            user_id=uuid.UUID(claims["sub"]),
            tenant_id=uuid.UUID(claims["tenant_id"]),
            role=Role(claims["role"]),
            staff_id=uuid.UUID(staff_id) if staff_id else None,
        )
    except (jwt.InvalidTokenError, ValueError) as exc:
        raise UnauthenticatedError("The access token is invalid or has expired.") from exc
