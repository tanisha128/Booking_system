from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from receptionist.core.deps import get_redis, get_session
from receptionist.core.errors import NotFoundError
from receptionist.main import create_app
from tests.conftest import SettingsFactory


class _Payload(BaseModel):
    count: int


def _add_test_routes(app: FastAPI) -> None:
    @app.get("/test/not-found")
    async def raise_not_found() -> None:
        raise NotFoundError("Booking not found.", details={"booking_id": "b1"})

    @app.get("/test/crash")
    async def crash() -> None:
        raise RuntimeError("secret internal detail")

    @app.post("/test/validate")
    async def validate(payload: _Payload) -> _Payload:
        return payload


@pytest.fixture
def app(make_settings: SettingsFactory) -> FastAPI:
    app = create_app(make_settings())
    _add_test_routes(app)
    return app


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    # Engine and Redis clients connect lazily, so the lifespan runs without servers.
    with TestClient(app) as client:
        yield client


def test_liveness(client: TestClient) -> None:
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_generates_request_id(client: TestClient) -> None:
    response = client.get("/healthz")

    assert len(response.headers["X-Request-ID"]) == 32


def test_echoes_valid_request_id(client: TestClient) -> None:
    response = client.get("/healthz", headers={"X-Request-ID": "abc-123"})

    assert response.headers["X-Request-ID"] == "abc-123"


def test_replaces_unsafe_request_id(client: TestClient) -> None:
    response = client.get("/healthz", headers={"X-Request-ID": "bad id\nforged=log"})

    assert response.headers["X-Request-ID"] != "bad id\nforged=log"
    assert len(response.headers["X-Request-ID"]) == 32


def test_app_error_uses_envelope(client: TestClient) -> None:
    response = client.get("/test/not-found")

    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "code": "not_found",
            "message": "Booking not found.",
            "details": {"booking_id": "b1"},
        }
    }


def test_unknown_route_uses_envelope(client: TestClient) -> None:
    response = client.get("/nope")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_validation_error_uses_envelope(client: TestClient) -> None:
    response = client.post("/test/validate", json={"count": "many"})

    assert response.status_code == 422
    body = response.json()["error"]
    assert body["code"] == "validation_error"
    assert body["details"][0]["loc"] == ["body", "count"]


def test_unhandled_error_is_logged_and_hidden(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    response = client.get("/test/crash", headers={"X-Request-ID": "crash-1"})

    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == "crash-1"
    body = response.json()["error"]
    assert body == {
        "code": "internal_error",
        "message": "An unexpected error occurred.",
        "details": {"request_id": "crash-1"},
    }
    assert "secret internal detail" not in response.text
    assert any(r.exc_info and r.getMessage() == "unhandled error" for r in caplog.records)


def test_access_log_has_no_query_string(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")

    client.get("/healthz?phone=%2B15551234567")

    access = [r for r in caplog.records if r.getMessage() == "request completed"]
    assert access[-1].__dict__["path"] == "/healthz"
    assert access[-1].__dict__["status_code"] == 200
    assert "5551234567" not in str(access[-1].__dict__)


class _Healthy:
    async def execute(self, _: object) -> None:
        return None

    async def ping(self) -> bool:
        return True


class _Broken:
    async def ping(self) -> bool:
        raise ConnectionError("redis down")


def test_readiness_ok(app: FastAPI, client: TestClient) -> None:
    app.dependency_overrides[get_session] = _Healthy
    app.dependency_overrides[get_redis] = _Healthy

    response = client.get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok", "redis": "ok"}}


def test_readiness_reports_failed_dependency(app: FastAPI, client: TestClient) -> None:
    app.dependency_overrides[get_session] = _Healthy
    app.dependency_overrides[get_redis] = _Broken

    response = client.get("/readyz")

    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "ok", "redis": "failed"}


def test_docs_disabled_in_prod(make_settings: SettingsFactory) -> None:
    app = create_app(make_settings(app_env="prod"))

    with TestClient(app) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404
