"""One photo from the robot's camera, as a JPEG (this fork's ``GET /api/camera/photo``).

The reader connects to the daemon's own camera feed for the one frame and
leaves again, so nothing extra runs between photos and no photo is kept.

Off until the owner allows it. The choice is saved on the robot, so it holds for
everyone who asks over the REST API: Studio's MCP server and the relay's.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from threading import Lock
from typing import Optional

from reachy_mini.media.camera_constants import CameraSpecs

PHOTO_TIMEOUT_S = 4.0
PICTURES_FILE_ENV = "REACHY_MINI_PICTURES_FILE"
DEFAULT_PICTURES_FILE = "~/.config/reachy_mini/pictures.json"
_one_at_a_time = Lock()


def _pictures_file() -> Path:
    return Path(os.environ.get(PICTURES_FILE_ENV) or DEFAULT_PICTURES_FILE).expanduser()


def pictures_allowed() -> bool:
    """Whether the owner lets AI apps take pictures (no, unless saved as yes)."""
    try:
        saved = json.loads(_pictures_file().read_text(encoding="utf-8"))
        return bool(saved["allowed"] is True)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def allow_pictures(allowed: bool) -> None:
    """Save whether AI apps may take pictures."""
    path = _pictures_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"allowed": allowed}) + "\n", encoding="utf-8")


def take_photo(
    camera_specs: CameraSpecs, timeout_s: float = PHOTO_TIMEOUT_S
) -> Optional[bytes]:
    """Return the camera's current picture as JPEG bytes, or None without one.

    Blocks until a frame arrives (well under a second normally): call it off
    the event loop.
    """
    from gi.repository import Gst

    from reachy_mini.media.camera_gstreamer import GStreamerCamera
    from reachy_mini.utils.daemon import is_local_camera_available

    with _one_at_a_time:
        if not is_local_camera_available():
            return None
        camera = GStreamerCamera(log_level="WARNING", camera_specs=camera_specs)
        try:
            # Not camera.open(): its watch thread and 5 s timer are for readers that
            # stay, and would keep each photo's pipeline (and its files) open.
            camera.pipeline.set_state(Gst.State.PLAYING)
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                jpeg = camera.read_jpeg()
                if jpeg:
                    return jpeg
            return None
        finally:
            camera.close()
