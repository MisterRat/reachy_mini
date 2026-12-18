"""Idle behaviour settings (see reachy_mini.daemon.idle)."""

from dataclasses import asdict
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from reachy_mini.daemon.idle import IdleEngine

router = APIRouter(prefix="/idle")


class IdleUpdate(BaseModel):
    """Fields to change; anything left out keeps its current value."""

    enabled: Optional[bool] = None
    breathing: Optional[bool] = None
    look_around: Optional[bool] = None
    antennas: Optional[bool] = None
    moves: Optional[bool] = None
    pace: Optional[Literal["calm", "normal", "lively"]] = None
    start_after_s: Optional[int] = Field(None, ge=5, le=3600)
    time_limit_min: Optional[int] = Field(None, ge=0, le=1440)


def _engine(request: Request) -> IdleEngine:
    engine = getattr(request.app.state.daemon, "idle", None)
    if not isinstance(engine, IdleEngine):
        raise HTTPException(status_code=503, detail="Idle behaviours are not available")
    return engine


def _body(engine: IdleEngine) -> dict[str, Any]:
    return {"settings": asdict(engine.settings), "status": engine.status()}


@router.get("")
async def get_idle(request: Request) -> dict[str, Any]:
    """Return the idle settings and what the robot is doing."""
    return _body(_engine(request))


@router.put("")
async def set_idle(update: IdleUpdate, request: Request) -> dict[str, Any]:
    """Change idle settings (saved on the robot)."""
    engine = _engine(request)
    merged = {**asdict(engine.settings), **update.model_dump(exclude_none=True)}
    from reachy_mini.daemon.idle import IdleSettings

    engine.update(IdleSettings.from_dict(merged))
    return _body(engine)
