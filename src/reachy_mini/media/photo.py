"""One photo from the robot's camera, as a JPEG (this fork's ``GET /api/camera/photo``).

The reader connects to the daemon's own camera feed for the one frame and
leaves again, so nothing extra runs between photos and no photo is kept.
"""

from __future__ import annotations

import time
from threading import Lock
from typing import Optional

from reachy_mini.media.camera_constants import CameraSpecs

PHOTO_TIMEOUT_S = 4.0
_one_at_a_time = Lock()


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
