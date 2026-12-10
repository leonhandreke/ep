"""HTTP Basic authentication (``ep.auth``): off by default; with credentials set, the
API, the relay's WebSockets and the Subsonic API need them, ``/health`` does not."""

import hashlib
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from ep.main import app
from ep.settings import Settings, get_settings

AUTH = ("leon", "s3cret:pw")


@pytest.fixture
def auth_client(client: TestClient, settings: Settings) -> Iterator[TestClient]:
    with_auth = settings.model_copy(update={"auth_username": AUTH[0], "auth_password": AUTH[1]})
    app.dependency_overrides[get_settings] = lambda: with_auth
    yield client


def subsonic(client: TestClient, **params: str) -> dict[str, object]:
    response = client.get("/subsonic/rest/ping.view", params={"f": "json", **params})
    assert response.status_code == 200
    return response.json()["subsonic-response"]


def test_off_by_default(client: TestClient) -> None:
    assert client.get("/api/server").status_code == 200
    assert subsonic(client)["status"] == "ok"


def test_api_needs_the_credentials(auth_client: TestClient) -> None:
    response = auth_client.get("/api/server")
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Basic ")
    assert auth_client.get("/api/server", auth=("leon", "wrong")).status_code == 401
    assert auth_client.get("/api/server", auth=("other", AUTH[1])).status_code == 401
    assert auth_client.get("/api/server", headers={"Authorization": "Basic !!"}).status_code == 401
    assert auth_client.get("/api/server", auth=AUTH).status_code == 200
    assert auth_client.get("/openapi.json").status_code == 401


def test_health_stays_open(auth_client: TestClient) -> None:
    assert auth_client.get("/health").status_code == 200


def test_relay_websocket_needs_the_credentials(auth_client: TestClient) -> None:
    with (
        pytest.raises(WebSocketDisconnect) as refused,
        auth_client.websocket_connect("/api/relay/control"),
    ):
        pass
    assert refused.value.code == 1008


def test_subsonic_credentials(auth_client: TestClient) -> None:
    assert subsonic(auth_client)["error"] == {"code": 40, "message": "Wrong username or password"}
    assert subsonic(auth_client, u="leon", p="wrong")["status"] == "failed"
    assert subsonic(auth_client, u="leon", p=AUTH[1])["status"] == "ok"
    assert subsonic(auth_client, u="leon", p="enc:" + AUTH[1].encode().hex())["status"] == "ok"
    assert subsonic(auth_client, u="leon", p="enc:zz")["status"] == "failed"
    token = hashlib.md5((AUTH[1] + "salt").encode()).hexdigest()
    assert subsonic(auth_client, u="leon", t=token, s="salt")["status"] == "ok"
    assert subsonic(auth_client, u="leon", t=token, s="other")["status"] == "failed"
    assert subsonic(auth_client, u="other", t=token, s="salt")["status"] == "failed"
    response = auth_client.get("/subsonic/rest/ping.view", params={"f": "json"}, auth=AUTH)
    assert response.json()["subsonic-response"]["status"] == "ok"


def test_both_or_neither() -> None:
    with pytest.raises(ValidationError):
        Settings(auth_username="leon")
    with pytest.raises(ValidationError):
        Settings(auth_password="x")
    with pytest.raises(ValidationError):
        Settings(auth_username="a:b", auth_password="x")
