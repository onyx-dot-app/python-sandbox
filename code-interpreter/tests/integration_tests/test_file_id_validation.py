"""File IDs must only address files that the storage service itself issued."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import routes
from app.main import create_app
from app.services.file_storage import FileStorageService

SECRET: bytes = b"outside-storage-secret"


@pytest.fixture()
def storage_layout(tmp_path: Path) -> tuple[FileStorageService, Path]:
    storage_dir = tmp_path / "storage"
    secret = tmp_path / "secret.txt"
    secret.write_bytes(SECRET)
    return FileStorageService(storage_dir), secret


def _bad_ids(secret: Path) -> list[str]:
    return [
        str(secret),
        "../secret.txt",
        "./../secret.txt",
        f"{uuid.uuid4()}/../../secret.txt",
        "%2e%2e%2fsecret.txt",
        "..%2Fsecret.txt",
        "..\\secret.txt",
        "",
        ".",
        "..",
        str(uuid.uuid4()).upper(),
        f"{uuid.uuid4()}\x00",
        f" {uuid.uuid4()}",
    ]


def test_get_file_rejects_ids_that_leave_storage(
    storage_layout: tuple[FileStorageService, Path],
) -> None:
    storage, secret = storage_layout
    for bad_id in _bad_ids(secret):
        with pytest.raises(FileNotFoundError):
            storage.get_file(bad_id)


def test_delete_file_rejects_ids_that_leave_storage(
    storage_layout: tuple[FileStorageService, Path],
) -> None:
    storage, secret = storage_layout
    for bad_id in _bad_ids(secret):
        assert storage.delete_file(bad_id) is False
    assert secret.read_bytes() == SECRET


def test_symlink_in_storage_is_not_followed(
    storage_layout: tuple[FileStorageService, Path],
) -> None:
    storage, secret = storage_layout
    link_id = str(uuid.uuid4())
    (storage.storage_dir / link_id).symlink_to(secret)

    with pytest.raises(FileNotFoundError):
        storage.get_file(link_id)
    assert storage.delete_file(link_id) is False
    assert secret.read_bytes() == SECRET


def test_issued_ids_still_work(storage_layout: tuple[FileStorageService, Path]) -> None:
    storage, _ = storage_layout
    file_id = storage.save_file(b"data", "data.txt")

    content, metadata = storage.get_file(file_id)

    assert content == b"data"
    assert metadata.filename == "data.txt"
    assert storage.delete_file(file_id) is True


@pytest.fixture()
def client_with_storage(
    storage_layout: tuple[FileStorageService, Path], monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, Path]:
    storage, secret = storage_layout
    monkeypatch.setattr(routes, "_file_storage", storage)
    return TestClient(create_app()), secret


@pytest.mark.parametrize("route", ["/v1/execute", "/v1/execute/stream", "/v1/sessions"])
def test_routes_reject_file_ids_that_leave_storage(
    client_with_storage: tuple[TestClient, Path], route: str
) -> None:
    client, secret = client_with_storage
    for bad_id in (str(secret), "../secret.txt"):
        body: dict[str, object] = {"files": [{"path": "f.txt", "file_id": bad_id}]}
        if route != "/v1/sessions":
            body["code"] = "print(open('f.txt').read())"
        response = client.post(route, json=body)

        assert response.status_code == 404, response.text
        assert SECRET.decode() not in response.text


def test_download_rejects_encoded_traversal(client_with_storage: tuple[TestClient, Path]) -> None:
    client, _ = client_with_storage
    for path in ("/v1/files/..%2Fsecret.txt", "/v1/files/%2e%2e%2fsecret.txt", "/v1/files/.."):
        response = client.get(path)

        assert response.status_code == 404
        assert SECRET.decode() not in response.text
