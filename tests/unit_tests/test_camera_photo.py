"""GET /camera/photo: one JPEG from the camera, over the REST API."""

import asyncio
import gc
import os
import struct
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from reachy_mini.daemon.app.dependencies import get_daemon
from reachy_mini.daemon.app.routers import camera, move
from reachy_mini.media import photo
from reachy_mini.media.camera_constants import CameraSpecs


@pytest.fixture(autouse=True)
def _pictures_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Start with pictures allowed (kept away from this computer's own file)."""
    monkeypatch.setenv(photo.PICTURES_FILE_ENV, str(tmp_path / "cfg" / "pictures.json"))
    photo.allow_pictures(True)


def _client(*, released: bool = False, available: bool = True) -> TestClient:
    daemon = SimpleNamespace(
        status=lambda: SimpleNamespace(camera_specs_name="lite"),
        media_released=released,
        media_available=available,
    )
    app = FastAPI()
    app.include_router(camera.router)
    app.dependency_overrides[get_daemon] = lambda: daemon
    return TestClient(app)


def test_photo_is_a_jpeg_nobody_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    """The picture comes back as it was taken."""
    monkeypatch.setattr(photo, "take_photo", lambda specs: b"\xff\xd8jpeg")
    r = _client().get("/camera/photo")
    assert r.status_code == 200
    assert r.content == b"\xff\xd8jpeg"
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "no-store"


def test_photo_says_why_there_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """Released, stopped and silent cameras each give their reason."""
    monkeypatch.setattr(photo, "take_photo", lambda specs: None)
    for client, why in (
        (_client(released=True), "in use by an app"),
        (_client(available=False), "not running"),
        (_client(), "gave no picture"),
    ):
        r = client.get("/camera/photo")
        assert r.status_code == 503
        assert why in r.json()["detail"]


def test_off_until_the_owner_allows_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """No choice or a broken file means no; the switch works at once, both ways."""
    taken: list[int] = []
    monkeypatch.setattr(photo, "take_photo", lambda specs: taken.append(1) or b"x")
    client = _client()
    photo._pictures_file().unlink()
    assert client.get("/camera/photo/allowed").json() == {"allowed": False}
    r = client.get("/camera/photo")
    assert r.status_code == 403 and "turned off" in r.json()["detail"]
    for broken in ("not json", "[]", '{"allowed": "no"}'):
        photo._pictures_file().write_text(broken)
        assert client.get("/camera/photo").status_code == 403
    assert not taken

    assert (
        client.put("/camera/photo/allowed", json={"allowed": True}).status_code == 200
    )
    assert client.get("/camera/photo").status_code == 200
    client.put("/camera/photo/allowed", json={"allowed": False})
    assert client.get("/camera/photo").status_code == 403
    assert len(taken) == 1


def test_photo_waits_for_the_move(monkeypatch: pytest.MonkeyPatch) -> None:
    """Asked for in the middle of a move, the picture is taken after it."""
    order: list[str] = []
    monkeypatch.setattr(
        photo, "take_photo", lambda specs: order.append("photo") or b"x"
    )
    daemon = SimpleNamespace(
        status=lambda: SimpleNamespace(camera_specs_name="lite"),
        media_released=False,
        media_available=True,
    )

    async def scenario() -> None:
        async def moving() -> None:
            await asyncio.sleep(0.2)
            order.append("move done")

        key = uuid4()
        move.move_tasks[key] = asyncio.create_task(moving())
        try:
            await camera.get_camera_photo(daemon)  # type: ignore[arg-type]
        finally:
            move.move_tasks.pop(key)

    asyncio.run(scenario())
    assert order == ["move done", "photo"]


@pytest.mark.video
def test_take_photo_from_the_camera_feed(ipc_video_source: CameraSpecs) -> None:
    """Real frames: several photos in a row, each a full picture of the test card."""
    width, height = ipc_video_source.default_resolution.value[:2]
    for _ in range(3):
        started = time.monotonic()
        jpeg = photo.take_photo(ipc_video_source)
        assert jpeg is not None
        assert time.monotonic() - started < photo.PHOTO_TIMEOUT_S
        assert jpeg[:2] == b"\xff\xd8" and jpeg[-2:] == b"\xff\xd9"
        frame = jpeg.index(b"\xff\xc0")  # the header with the picture's size
        assert struct.unpack(">HH", jpeg[frame + 5 : frame + 9]) == (height, width)
        assert len(jpeg) > 10_000, "the picture is blank"


@pytest.mark.video
@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="needs Linux's /proc")
def test_photos_leave_nothing_open(ipc_video_source: CameraSpecs) -> None:
    """The daemon runs for weeks: a photo must not keep files or threads."""

    def held() -> tuple[int, int]:
        gc.collect()
        return len(os.listdir("/proc/self/fd")), threading.active_count()

    assert photo.take_photo(ipc_video_source)
    files, threads = held()
    for _ in range(10):
        assert photo.take_photo(ipc_video_source)
    files_after, threads_after = held()
    assert files_after <= files + 2
    assert threads_after <= threads
