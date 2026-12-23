"""Camera-related API routes.

Exposes camera specifications detected by the daemon so that clients
(SDK, REST, web UIs) can use the correct intrinsic matrix, distortion
coefficients, and available resolutions without hardcoding them.
"""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel

from reachy_mini.media.camera_constants import get_camera_specs_by_name
from reachy_mini.media.camera_utils import default_crop

from ...daemon import Daemon
from ..dependencies import get_daemon
from .move import move_tasks

router = APIRouter(prefix="/camera")

# A photo waits this long for a move in progress ("look left, then take a picture").
MOVE_WAIT_S = 4.0


class ResolutionInfo(BaseModel):
    """A single camera resolution entry."""

    name: str
    width: int
    height: int
    fps: int
    # Deprecated, always ignored: per-mode geometry is ``crop``.
    crop_factor: float


class CameraSpecsResponse(BaseModel):
    """Full camera specifications as detected by the daemon.

    ``K`` and ``D`` are in ``calibration_size`` pixels; the default stream
    shows the ``crop`` (x, y, w, h) region of that frame, so its matrix is
    ``fx * w_stream / w``, ``cx = (cx - x) * w_stream / w`` (same for y).
    """

    name: str
    available_resolutions: list[ResolutionInfo]
    default_resolution: ResolutionInfo
    K: list[list[float]]
    D: list[float]
    calibration_size: list[int]
    crop: list[int]


def _resolution_info(res) -> ResolutionInfo:  # type: ignore[no-untyped-def]
    """Convert a ``CameraResolution`` enum member to a ``ResolutionInfo``."""
    w, h, fps, crop = res.value
    return ResolutionInfo(
        name=res.name,
        width=w,
        height=h,
        fps=fps,
        crop_factor=crop,
    )


@router.get("/specs")
async def get_camera_specs(
    daemon: Daemon = Depends(get_daemon),
) -> CameraSpecsResponse:
    """Get the detected camera specifications.

    Returns the camera name, available resolutions, default resolution,
    intrinsic matrix (K) and distortion coefficients (D) for the camera
    that the daemon detected at startup.
    """
    specs = get_camera_specs_by_name(daemon.status().camera_specs_name)
    cal_w, cal_h = specs.calibration_size or specs.default_resolution.value[:2]
    return CameraSpecsResponse(
        name=specs.name,
        available_resolutions=[
            _resolution_info(r) for r in specs.available_resolutions
        ],
        default_resolution=_resolution_info(specs.default_resolution),
        K=specs.K.tolist(),
        D=specs.D.tolist(),
        calibration_size=[cal_w, cal_h],
        crop=list(default_crop(specs)),
    )


@router.get(
    "/photo",
    response_class=Response,
    responses={
        200: {"content": {"image/jpeg": {}}, "description": "The picture."},
        503: {"description": "The camera can't take a picture right now."},
    },
)
async def get_camera_photo(daemon: Daemon = Depends(get_daemon)) -> Response:
    """Take one picture with the robot's camera and return it as a JPEG.

    Waits a few seconds for a move in progress to finish, so the picture shows
    where the head was asked to look. The picture is not kept on the robot.
    """
    # Imported here: it needs GStreamer, which a robot without media may lack.
    from reachy_mini.media.photo import take_photo

    if daemon.media_released:
        raise HTTPException(503, "The camera is in use by an app on the robot.")
    if not daemon.media_available:
        raise HTTPException(503, "The robot's camera is not running.")
    if move_tasks:
        await asyncio.wait(list(move_tasks.values()), timeout=MOVE_WAIT_S)
    specs = get_camera_specs_by_name(daemon.status().camera_specs_name)
    jpeg = await asyncio.to_thread(take_photo, specs)
    if jpeg is None:
        raise HTTPException(503, "The robot's camera gave no picture.")
    return Response(
        jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"}
    )
