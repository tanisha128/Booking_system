"""A caller must never be told "booked" when the commit then fails."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Self

from fastapi import FastAPI
from fastapi.testclient import TestClient

from receptionist.core.deps import TenantSessionDep
from receptionist.core.security import Principal, Role, create_access_token
from receptionist.main import create_app
from tests.conftest import SettingsFactory


class _SessionWhoseCommitFails:
    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[None]:
        yield
        raise ConnectionError("the database went away during commit")

    async def execute(self, *_: object, **__: object) -> None:
        return None


def _app(make_settings: SettingsFactory) -> tuple[FastAPI, dict[str, str]]:
    settings = make_settings()
    app = create_app(settings)

    @app.post("/test/write")
    async def write(_session: TenantSessionDep) -> dict[str, str]:
        return {"status": "booked"}

    principal = Principal(uuid.uuid4(), uuid.uuid4(), Role.OWNER)
    token = create_access_token(principal, settings)
    return app, {"Authorization": f"Bearer {token}"}


def test_a_failed_commit_is_reported_to_the_client(make_settings: SettingsFactory) -> None:
    app, headers = _app(make_settings)

    with TestClient(app) as client:
        app.state.session_factory = _SessionWhoseCommitFails
        response = client.post("/test/write", headers=headers)

    assert response.status_code == 500
    assert "booked" not in response.text
