"""Volume control API routes.

This exposes:
- get current volume
- set volume
- same for microphone
- play test sound (optional)
"""

import json
import logging
import os
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from reachy_mini.daemon.app.dependencies import get_backend
from reachy_mini.daemon.backend.abstract import Backend

from .volume_control import VolumeControl, get_volume_control

router = APIRouter(prefix="/volume")
logger = logging.getLogger(__name__)

# The VolumeControl singleton now lives in volume_control.get_volume_control()
# so the WebRTC command handler in the backend can share the same instance.
# Kept as a thin alias here to minimise this diff.
_get_volume_control = get_volume_control


class VolumeRequest(BaseModel):
    """Request model for setting volume."""

    volume: int = Field(..., ge=0, le=100, description="Volume level (0-100)")


class VolumeResponse(BaseModel):
    """Response model for volume operations."""

    volume: int
    platform: str
    device: str


class TestSoundResponse(BaseModel):
    """Response model for test sound operations."""

    status: str
    message: str


# ---- Volume the robot starts with ----

STARTUP_VOLUME = 75
STARTUP_VOLUME_FILE_ENV = "REACHY_MINI_VOLUME_FILE"


def _startup_file() -> Path:
    return Path(
        os.environ.get(STARTUP_VOLUME_FILE_ENV)
        or Path.home() / ".config" / "reachy_mini" / "volume.json"
    )


def load_startup_volume() -> int:
    """Return the speaker volume the robot starts with (75 unless changed)."""
    try:
        value = json.loads(_startup_file().read_text()).get("startup")
    except (OSError, ValueError, AttributeError):
        return STARTUP_VOLUME
    return value if isinstance(value, int) and 0 <= value <= 100 else STARTUP_VOLUME


def save_startup_volume(volume: int) -> None:
    """Remember the speaker volume the robot starts with."""
    if not 0 <= volume <= 100:
        raise ValueError(f"volume must be 0-100, not {volume}")
    path = _startup_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"startup": volume}))


def apply_startup_volume() -> None:
    """Set the speaker to the start-up volume (called once when the daemon starts)."""
    volume = load_startup_volume()
    try:
        ok = get_volume_control().set_output_volume(volume)
    except Exception as e:  # noqa: BLE001 - never stop the daemon over the volume
        logger.warning(f"Couldn't set the start-up volume: {e}")
        return
    logger.info(f"Start-up volume {volume}%" + ("" if ok else " (failed)"))


# ---- Helpers ----


def _read_volume(
    getter: Callable[[], int], vc: VolumeControl, device_name: str, error_detail: str
) -> VolumeResponse:
    """Read a volume value and return a VolumeResponse or raise on failure."""
    volume = getter()
    if volume < 0:
        raise HTTPException(status_code=500, detail=error_detail)
    return VolumeResponse(volume=volume, platform=vc.platform_name, device=device_name)


def _write_volume(
    setter: Callable[[int], bool],
    volume: int,
    vc: VolumeControl,
    device_name: str,
    error_detail: str,
) -> VolumeResponse:
    """Write a volume value and return a VolumeResponse or raise on failure."""
    if not setter(volume):
        raise HTTPException(status_code=500, detail=error_detail)
    return VolumeResponse(volume=volume, platform=vc.platform_name, device=device_name)


# ---- Speaker volume endpoints ----


@router.get("/current")
async def get_volume() -> VolumeResponse:
    """Get the current output volume level."""
    vc = _get_volume_control()
    return _read_volume(
        vc.get_output_volume, vc, vc.output_device.name, "Failed to get volume"
    )


@router.post("/set")
async def set_volume(volume_req: VolumeRequest) -> VolumeResponse:
    """Set the output volume level."""
    vc = _get_volume_control()
    return _write_volume(
        vc.set_output_volume,
        volume_req.volume,
        vc,
        vc.output_device.name,
        "Failed to set volume",
    )


@router.get("/startup")
async def get_startup_volume() -> dict[str, int]:
    """Return the speaker volume the robot starts with."""
    return {"volume": load_startup_volume()}


@router.post("/startup")
async def set_startup_volume(volume_req: VolumeRequest) -> dict[str, int]:
    """Change the speaker volume the robot starts with (saved on the robot)."""
    save_startup_volume(volume_req.volume)
    return {"volume": volume_req.volume}


@router.post("/test-sound")
async def play_test_sound(backend: Backend = Depends(get_backend)) -> TestSoundResponse:
    """Play a test sound."""
    try:
        backend.play_sound("impatient1.wav")
        return TestSoundResponse(status="ok", message="Test sound played")
    except Exception as e:
        msg = str(e).lower()

        if "device unavailable" in msg or "-9985" in msg:
            logger.warning(
                "Test sound request while audio device is busy (likely GStreamer): %s",
                e,
            )
            return TestSoundResponse(
                status="busy",
                message="Audio device is currently in use, test sound was skipped.",
            )

        logger.error("Failed to play test sound: %s", e, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Failed to play test sound (see logs for details)",
        )


# ---- Microphone volume endpoints ----


@router.get("/microphone/current")
async def get_microphone_volume() -> VolumeResponse:
    """Get the current microphone input volume level."""
    vc = _get_volume_control()
    return _read_volume(
        vc.get_input_volume, vc, vc.input_device.name, "Failed to get microphone volume"
    )


@router.post("/microphone/set")
async def set_microphone_volume(volume_req: VolumeRequest) -> VolumeResponse:
    """Set the microphone input volume level."""
    vc = _get_volume_control()
    return _write_volume(
        vc.set_input_volume,
        volume_req.volume,
        vc,
        vc.input_device.name,
        "Failed to set microphone volume",
    )
