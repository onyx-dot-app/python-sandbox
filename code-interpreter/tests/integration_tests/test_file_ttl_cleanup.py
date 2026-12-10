"""Tests for the FILE_TTL_SEC sweep of the file store.

Uploaded and generated files must not outlive FILE_TTL_SEC. Before the sweep
was wired into the lifespan, nothing deleted them and the store grew without
bound.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Generator
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import _cleanup_expired_files_once, create_app
from app.services.file_storage import FileStorageService

TTL_SEC = 3600


@pytest.fixture
def storage(tmp_path: Path) -> Generator[FileStorageService, None, None]:
    service = FileStorageService(tmp_path)
    with patch("app.main.get_file_storage", return_value=service):
        yield service


def _age(path: Path, age_sec: float) -> None:
    stamp = time.time() - age_sec
    os.utime(path, (stamp, stamp))


def _age_file(storage: FileStorageService, file_id: str, age_sec: float) -> None:
    """Make ``file_id`` look ``age_sec`` old, in its metadata and on disk."""
    meta_path = storage.storage_dir / f"{file_id}.meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["upload_time"] -= age_sec
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    _age(storage.storage_dir / file_id, age_sec)
    _age(meta_path, age_sec)


def test_cleanup_pass_deletes_expired_files_and_keeps_fresh(
    storage: FileStorageService,
) -> None:
    expired_id = storage.save_file(b"old", "old.csv")
    fresh_id = storage.save_file(b"new", "new.csv")
    _age_file(storage, expired_id, TTL_SEC + 60)

    with patch("app.main.get_settings") as settings:
        settings.return_value.file_ttl_sec = TTL_SEC
        asyncio.run(_cleanup_expired_files_once())

    assert not (storage.storage_dir / expired_id).exists()
    assert not (storage.storage_dir / f"{expired_id}.meta.json").exists()
    assert storage.get_file(fresh_id)[0] == b"new"
    assert (storage.storage_dir / f"{fresh_id}.meta.json").exists()


def test_cleanup_deletes_files_with_missing_or_corrupt_metadata(
    storage: FileStorageService,
) -> None:
    orphan = storage.storage_dir / "orphan-data"
    orphan.write_bytes(b"no metadata")
    _age(orphan, TTL_SEC + 60)

    corrupt_id = storage.save_file(b"x", "x.txt")
    corrupt_meta = storage.storage_dir / f"{corrupt_id}.meta.json"
    corrupt_meta.write_text("{not json", encoding="utf-8")
    _age(corrupt_meta, TTL_SEC + 60)

    fresh_orphan = storage.storage_dir / "fresh-orphan"
    fresh_orphan.write_bytes(b"still being written")

    assert storage.cleanup_expired_files(TTL_SEC) == 2

    assert sorted(p.name for p in storage.storage_dir.iterdir()) == ["fresh-orphan"]


def test_cleanup_tolerates_files_deleted_concurrently(storage: FileStorageService) -> None:
    file_id = storage.save_file(b"gone", "gone.txt")
    _age_file(storage, file_id, TTL_SEC + 60)

    real_delete = storage.delete_file

    def _delete_after_concurrent_delete(target_id: str) -> bool:
        real_delete(target_id)  # A DELETE request wins the race.
        return real_delete(target_id)

    with patch.object(storage, "delete_file", side_effect=_delete_after_concurrent_delete):
        assert storage.cleanup_expired_files(TTL_SEC) == 0

    assert list(storage.storage_dir.iterdir()) == []


def test_cleanup_pass_never_raises(storage: FileStorageService) -> None:
    with patch.object(storage, "cleanup_expired_files", side_effect=OSError("disk gone")):
        asyncio.run(_cleanup_expired_files_once())  # must not raise


@pytest.mark.parametrize(("interval_sec", "expected_intervals"), [(120, [120]), (0, [])])
def test_lifespan_starts_file_cleanup_loop(
    interval_sec: int, expected_intervals: list[int]
) -> None:
    started: list[int] = []
    cancelled: list[bool] = []

    async def _fake_loop(interval_sec: int) -> None:
        started.append(interval_sec)
        try:
            await asyncio.Event().wait()  # park until the lifespan cancels us
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    with (
        patch("app.main.FILE_CLEANUP_INTERVAL_SEC", interval_sec),
        patch("app.main._ensure_docker_image_available"),
        patch("app.main._reap_expired_sessions_once", new=AsyncMock()),
        patch("app.main._file_cleanup_loop", new=_fake_loop),
        TestClient(create_app()),
    ):
        pass

    assert started == expected_intervals
    assert cancelled == [True] * len(expected_intervals)
