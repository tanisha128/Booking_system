"""Shared helpers for tests that exercise the REST API over real Postgres."""

import uuid
from datetime import UTC, datetime, timedelta

from receptionist.core.config import Settings
from receptionist.core.security import Principal, Role, create_access_token
from tests.integration.factories import SeededTenant

Headers = dict[str, str]


def next_monday_at(hour: int, minute: int = 0) -> datetime:
    """A Monday at least a week ahead, UTC, so the booking rules see a future time."""
    today = datetime.now(UTC).replace(hour=hour, minute=minute, second=0, microsecond=0)
    return today + timedelta(days=7 + (7 - today.weekday()) % 7)


def auth(
    settings: Settings,
    tenant: SeededTenant,
    role: Role = Role.OWNER,
    staff_id: uuid.UUID | None = None,
) -> Headers:
    principal = Principal(
        user_id=tenant.user_id, tenant_id=tenant.tenant_id, role=role, staff_id=staff_id
    )
    return {"Authorization": f"Bearer {create_access_token(principal, settings)}"}


def booking_body(
    tenant: SeededTenant, staff_id: uuid.UUID, start: datetime, phone: str = "+15550100001"
) -> dict[str, object]:
    return {
        "staff_id": str(staff_id),
        "service_id": str(tenant.service_id),
        "start": start.isoformat(),
        "customer": {"phone": phone, "name": "Asha"},
    }
