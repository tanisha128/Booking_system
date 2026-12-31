"""Login, tokens, and the SECURITY DEFINER lookups that run before a tenant is known."""

import uuid

import httpx2
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from receptionist.core.config import Settings
from receptionist.core.errors import ConflictError, NotFoundError
from receptionist.core.security import Principal, Role, create_access_token
from receptionist.modules.tenancy.service import (
    provision_tenant,
    provision_user,
    reset_password,
    resolve_tenant_for_number,
)
from tests.integration.factories import Sessions, random_e164, seed_tenant

PASSWORD = "a-long-enough-password"
LOGIN = "/api/v1/auth/login"


def _email() -> str:
    return f"owner-{uuid.uuid4().hex}@example.com"


async def _tenant_with_owner(sessions: Sessions, email: str) -> uuid.UUID:
    return await provision_tenant(
        sessions, name="Clinic", timezone="UTC", owner_email=email, owner_password=PASSWORD
    )


async def test_login_returns_a_working_token(
    api: httpx2.AsyncClient, app_sessions: Sessions
) -> None:
    email = _email()
    tenant_id = await _tenant_with_owner(app_sessions, email)

    response = await api.post(LOGIN, json={"email": email, "password": PASSWORD})

    assert response.status_code == 200
    body = response.json()
    assert body["tenant_id"] == str(tenant_id)
    assert body["role"] == "owner"
    tenant = await api.get(
        "/api/v1/tenant", headers={"Authorization": f"Bearer {body['access_token']}"}
    )
    assert tenant.json()["id"] == str(tenant_id)


async def test_login_ignores_email_case(api: httpx2.AsyncClient, app_sessions: Sessions) -> None:
    email = _email()
    await _tenant_with_owner(app_sessions, email)

    response = await api.post(LOGIN, json={"email": email.upper(), "password": PASSWORD})

    assert response.status_code == 200


async def test_login_failures_are_indistinguishable(
    api: httpx2.AsyncClient, app_sessions: Sessions
) -> None:
    email = _email()
    await _tenant_with_owner(app_sessions, email)

    wrong_password = await api.post(LOGIN, json={"email": email, "password": "not-the-password"})
    unknown_email = await api.post(LOGIN, json={"email": _email(), "password": PASSWORD})

    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json() == unknown_email.json()
    assert wrong_password.json()["error"]["code"] == "invalid_credentials"
    assert wrong_password.headers["WWW-Authenticate"] == "Bearer"


async def test_deactivated_user_cannot_log_in(
    api: httpx2.AsyncClient, app_sessions: Sessions, owner_engine: AsyncEngine
) -> None:
    email = _email()
    await _tenant_with_owner(app_sessions, email)
    async with owner_engine.begin() as conn:
        await conn.execute(
            text("UPDATE users SET is_active = false WHERE email = :email"), {"email": email}
        )

    response = await api.post(LOGIN, json={"email": email, "password": PASSWORD})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"


async def test_an_email_can_only_be_registered_once_across_all_tenants(
    app_sessions: Sessions,
) -> None:
    email = _email()
    other = await seed_tenant(app_sessions)
    await _tenant_with_owner(app_sessions, email)

    with pytest.raises(ConflictError):
        await provision_user(
            app_sessions,
            tenant_id=other.tenant_id,
            email=email,
            password=PASSWORD,
            role=Role.MANAGER,
        )


async def test_reset_password_replaces_the_old_one(
    api: httpx2.AsyncClient, app_sessions: Sessions
) -> None:
    email = _email()
    await _tenant_with_owner(app_sessions, email)

    await reset_password(app_sessions, email=email.upper(), password="a-brand-new-password")

    old = await api.post(LOGIN, json={"email": email, "password": PASSWORD})
    new = await api.post(LOGIN, json={"email": email, "password": "a-brand-new-password"})
    assert old.status_code == 401
    assert new.status_code == 200


async def test_reset_password_for_an_unknown_email_fails(app_sessions: Sessions) -> None:
    with pytest.raises(NotFoundError):
        await reset_password(app_sessions, email=_email(), password="a-brand-new-password")


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer not-a-token"}, {"Authorization": "Basic abc"}],
    ids=["missing", "garbage", "wrong-scheme"],
)
async def test_protected_routes_reject_bad_credentials(
    headers: dict[str, str], api: httpx2.AsyncClient
) -> None:
    response = await api.get("/api/v1/tenant", headers=headers)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


async def test_token_signed_with_another_key_is_rejected(
    api: httpx2.AsyncClient, integration_settings: Settings, app_sessions: Sessions
) -> None:
    tenant = await seed_tenant(app_sessions)
    forger = integration_settings.model_copy(
        update={"jwt_secret": type(integration_settings.jwt_secret)("x" * 40)}
    )
    principal = Principal(tenant.user_id, tenant.tenant_id, Role.OWNER)

    response = await api.get(
        "/api/v1/tenant",
        headers={"Authorization": f"Bearer {create_access_token(principal, forger)}"},
    )

    assert response.status_code == 401


# --- The narrow bypass functions ---------------------------------------------------


async def test_runtime_role_sees_no_users_but_can_look_up_exactly_one_login(
    app_sessions: Sessions,
) -> None:
    email = _email()
    tenant_id = await _tenant_with_owner(app_sessions, email)

    async with app_sessions() as session, session.begin():
        visible = await session.scalar(text("SELECT count(*) FROM users"))
        found = (
            await session.execute(
                text("SELECT tenant_id FROM auth_find_user(:email)"), {"email": email}
            )
        ).all()
        pattern = (await session.execute(text("SELECT * FROM auth_find_user('%')"))).all()

    assert visible == 0
    assert [row[0] for row in found] == [tenant_id]
    assert pattern == []  # exact match only: it cannot be used to list accounts


async def test_dialed_number_resolves_to_its_tenant(
    app_sessions: Sessions, owner_engine: AsyncEngine
) -> None:
    tenant = await seed_tenant(app_sessions)
    async with owner_engine.connect() as conn:
        number = await conn.scalar(
            text("SELECT e164 FROM phone_numbers WHERE tenant_id = :t"),
            {"t": tenant.tenant_id},
        )
    assert isinstance(number, str)

    async with app_sessions() as session, session.begin():
        assert await resolve_tenant_for_number(session, number) == tenant.tenant_id
        assert await resolve_tenant_for_number(session, random_e164()) is None


@pytest.mark.parametrize(
    "function", ["auth_find_user", "resolve_tenant_by_phone_number", "expire_slot_holds"]
)
async def test_bypass_functions_pin_their_search_path(
    function: str, owner_engine: AsyncEngine, migrated: None
) -> None:
    """Without this, a caller could redirect a SECURITY DEFINER function to its own objects."""
    async with owner_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT prosecdef, proconfig FROM pg_proc WHERE proname = :name"),
                {"name": function},
            )
        ).one()

    assert row[0] is True
    assert any(setting.startswith("search_path=") for setting in row[1])


async def test_only_the_expected_functions_bypass_rls(
    owner_engine: AsyncEngine, migrated: None
) -> None:
    """A guard: any new way around RLS has to be added here deliberately."""
    async with owner_engine.connect() as conn:
        names = await conn.execute(
            text(
                "SELECT proname FROM pg_proc "
                "WHERE prosecdef AND pronamespace = 'public'::regnamespace"
            )
        )
        found = set(names.scalars().all())

    assert found == {
        "auth_find_user",
        "expire_slot_holds",
        "resolve_tenant_by_phone_number",
        # The worker's "which clinics have texts to handle?": tenant ids only, no rows.
        "tenants_with_bookings_soon",
        "tenants_with_messages_to_send",
        # Guest visits: a count of sample clinics, and deleting only expired sample clinics.
        "live_guest_tenants",
        "delete_expired_guest_tenants",
    }


# --- Signing up -------------------------------------------------------------------

SIGNUP = "/api/v1/auth/signup"


async def test_signup_makes_a_clinic_and_signs_its_owner_in(api: httpx2.AsyncClient) -> None:
    email = _email()

    response = await api.post(
        SIGNUP,
        json={
            "clinic_name": "  Green Leaf Clinic ",
            "email": email.upper(),
            "password": PASSWORD,
            "timezone": "Asia/Kolkata",
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["role"] == "owner"
    me = await api.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"}
    )
    assert me.json()["email"] == email
    assert me.json()["tenant"]["name"] == "Green Leaf Clinic"
    login = await api.post(LOGIN, json={"email": email, "password": PASSWORD})
    assert login.json()["tenant_id"] == body["tenant_id"]


async def test_signup_refuses_an_email_already_in_use(
    api: httpx2.AsyncClient, app_sessions: Sessions
) -> None:
    email = _email()
    await _tenant_with_owner(app_sessions, email)

    response = await api.post(
        SIGNUP, json={"clinic_name": "Second", "email": email, "password": PASSWORD}
    )

    assert response.status_code == 409
    assert response.json()["error"]["message"] == "That email is already registered."


@pytest.mark.parametrize(
    "changes",
    [
        {"password": "short"},
        {"email": "not-an-email"},
        {"clinic_name": ""},
        {"timezone": "Mars/Olympus"},
    ],
    ids=["short-password", "bad-email", "no-name", "bad-timezone"],
)
async def test_signup_checks_what_it_is_given(
    changes: dict[str, str], api: httpx2.AsyncClient
) -> None:
    body = {"clinic_name": "Clinic", "email": _email(), "password": PASSWORD, **changes}

    response = await api.post(SIGNUP, json=body)

    assert response.status_code == 422
