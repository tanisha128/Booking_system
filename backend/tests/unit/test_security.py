import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from receptionist.core.errors import ForbiddenError, UnauthenticatedError
from receptionist.core.security import (
    Principal,
    Role,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from tests.conftest import SettingsFactory

OWNER = Principal(user_id=uuid.uuid4(), tenant_id=uuid.uuid4(), role=Role.OWNER)


def _claims() -> dict[str, object]:
    now = datetime.now(UTC)
    return {
        "sub": str(OWNER.user_id),
        "tenant_id": str(OWNER.tenant_id),
        "role": "owner",
        "iat": now,
        "exp": now + timedelta(hours=1),
    }


def test_password_hash_round_trip() -> None:
    hashed = hash_password("correct horse battery")

    assert hashed != "correct horse battery"
    assert verify_password(hashed, "correct horse battery")
    assert not verify_password(hashed, "wrong")
    assert not verify_password("not-a-hash", "anything")


def test_token_round_trip(make_settings: SettingsFactory) -> None:
    settings = make_settings()
    staff = Principal(uuid.uuid4(), uuid.uuid4(), Role.STAFF, uuid.uuid4())

    assert decode_access_token(create_access_token(OWNER, settings), settings) == OWNER
    assert decode_access_token(create_access_token(staff, settings), settings) == staff


def test_expired_token_is_rejected(make_settings: SettingsFactory) -> None:
    settings = make_settings(jwt_ttl_minutes=1)
    token = create_access_token(OWNER, settings, now=datetime.now(UTC) - timedelta(minutes=5))

    with pytest.raises(UnauthenticatedError):
        decode_access_token(token, settings)


def test_token_signed_with_another_key_is_rejected(make_settings: SettingsFactory) -> None:
    other = make_settings(jwt_secret="another-signing-key-of-at-least-32-chars")
    token = create_access_token(OWNER, other)

    with pytest.raises(UnauthenticatedError):
        decode_access_token(token, make_settings())


def test_unsigned_token_is_rejected(make_settings: SettingsFactory) -> None:
    forged = jwt.encode(_claims(), key="", algorithm="none")

    with pytest.raises(UnauthenticatedError):
        decode_access_token(forged, make_settings())


@pytest.mark.parametrize("missing", ["tenant_id", "role", "sub", "exp"])
def test_token_missing_a_claim_is_rejected(missing: str, make_settings: SettingsFactory) -> None:
    settings = make_settings()
    claims = _claims()
    del claims[missing]
    token = jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm="HS256")

    with pytest.raises(UnauthenticatedError):
        decode_access_token(token, settings)


def test_staff_principal_is_pinned_to_their_own_schedule() -> None:
    own = uuid.uuid4()
    staff = Principal(uuid.uuid4(), uuid.uuid4(), Role.STAFF, own)

    assert staff.visible_staff(None) == own
    assert staff.visible_staff(own) == own
    with pytest.raises(ForbiddenError):
        staff.visible_staff(uuid.uuid4())


def test_owner_can_filter_by_any_staff() -> None:
    other = uuid.uuid4()

    assert OWNER.visible_staff(None) is None
    assert OWNER.visible_staff(other) == other
