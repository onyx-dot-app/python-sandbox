"""The /v1 API requires the shared bearer token; probes and metrics stay open."""

from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient

from app.auth import ALLOW_UNAUTHENTICATED_ENV, API_KEY_ENV, ApiKeyConfigError
from app.main import create_app

KEY: str = "k" * 40


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv(API_KEY_ENV, KEY)
    monkeypatch.delenv(ALLOW_UNAUTHENTICATED_ENV, raising=False)
    return TestClient(create_app())


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


PROTECTED: list[tuple[str, str]] = [
    ("POST", "/v1/execute"),
    ("POST", "/v1/execute/stream"),
    ("POST", "/v1/files"),
    ("GET", "/v1/files"),
    ("GET", "/v1/files/00000000-0000-0000-0000-000000000000"),
    ("DELETE", "/v1/files/00000000-0000-0000-0000-000000000000"),
    ("POST", "/v1/sessions"),
    ("DELETE", "/v1/sessions/code-session-x"),
    ("POST", "/v1/sessions/code-session-x/bash"),
]


@pytest.mark.parametrize(("method", "path"), PROTECTED)
@pytest.mark.parametrize(
    "headers",
    [
        {},
        _bearer("wrong"),
        _bearer(KEY[:-1]),
        _bearer(KEY + "x"),
        {"Authorization": KEY},
        {"Authorization": f"Basic {KEY}"},
        {"X-API-Key": KEY},
    ],
)
def test_requests_without_the_key_are_rejected(
    client: TestClient, method: str, path: str, headers: dict[str, str]
) -> None:
    response = client.request(method, path, headers=headers, json={"code": "print(1)"})

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_requests_with_the_key_are_accepted(client: TestClient) -> None:
    upload = client.post(
        "/v1/files",
        headers=_bearer(KEY),
        files={"file": ("a.txt", io.BytesIO(b"data"), "text/plain")},
    )
    assert upload.status_code == 201
    file_id = upload.json()["file_id"]

    assert client.get(f"/v1/files/{file_id}", headers=_bearer(KEY)).content == b"data"
    listed = client.get("/v1/files", headers={"authorization": f"bearer {KEY}"})
    assert listed.status_code == 200
    assert client.delete(f"/v1/files/{file_id}", headers=_bearer(KEY)).status_code == 204


@pytest.mark.parametrize("path", ["/health", "/metrics"])
def test_probes_and_metrics_need_no_key(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 200


def test_missing_key_refuses_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    monkeypatch.delenv(ALLOW_UNAUTHENTICATED_ENV, raising=False)

    with pytest.raises(ApiKeyConfigError, match=API_KEY_ENV):
        create_app()


def test_short_key_refuses_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(API_KEY_ENV, "short")

    with pytest.raises(ApiKeyConfigError, match="at least 32"):
        create_app()


def test_explicit_insecure_flag_turns_auth_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    monkeypatch.setenv(ALLOW_UNAUTHENTICATED_ENV, "true")

    response = TestClient(create_app()).get("/v1/files")

    assert response.status_code == 200


def test_key_wins_over_insecure_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(API_KEY_ENV, KEY)
    monkeypatch.setenv(ALLOW_UNAUTHENTICATED_ENV, "true")

    assert TestClient(create_app()).get("/v1/files").status_code == 401
