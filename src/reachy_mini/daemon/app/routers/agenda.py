"""Timers, alarms, reminders and lists (see reachy_mini.daemon.agenda)."""

from dataclasses import asdict
from typing import Any, Callable, Literal, Optional, TypeVar

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from reachy_mini.daemon.agenda import Agenda, AgendaError

router = APIRouter(prefix="/agenda")
T = TypeVar("T")


class NewItem(BaseModel):
    """A timer (seconds), or an alarm or reminder (seconds, or at + tz, with days to repeat)."""

    kind: Literal["timer", "alarm", "reminder"]
    label: str = ""
    seconds: Optional[float] = None
    at: Optional[str] = None
    days: Optional[list[int]] = None
    tz: str = ""


class Snooze(BaseModel):
    """How long to wait before ringing again."""

    minutes: float = 10


class ListEntries(BaseModel):
    """Entries to add to a list."""

    name: str
    entries: list[str] = Field(min_length=1, max_length=50)


class ListEntry(BaseModel):
    """One entry of a list, by id or by its words; none: the whole list."""

    name: str
    entry: Optional[str] = None


def _agenda(request: Request) -> Agenda:
    agenda = getattr(request.app.state.daemon, "agenda", None)
    if not isinstance(agenda, Agenda):
        raise HTTPException(status_code=503, detail="The agenda is not available")
    return agenda


def _try(do: Callable[[], T]) -> T:
    try:
        return do()
    except AgendaError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get("")
def get_agenda(request: Request) -> dict[str, Any]:
    """Return the timers, alarms, reminders and lists."""
    return _agenda(request).public()


@router.post("/items")
def add_item(item: NewItem, request: Request) -> dict[str, Any]:
    """Add a timer, an alarm or a reminder."""
    agenda = _agenda(request)
    return asdict(_try(lambda: agenda.add(**item.model_dump())))


@router.delete("/items/{item_id}")
def remove_item(item_id: str, request: Request) -> dict[str, Any]:
    """Delete one, ringing or not."""
    if not _agenda(request).remove(item_id):
        raise HTTPException(status_code=404, detail="It isn't there any more")
    return _agenda(request).public()


@router.post("/items/{item_id}/told")
def told_item(item_id: str, request: Request) -> dict[str, bool]:
    """Note that an app has spoken about a ringing or missed item."""
    return {"ok": _agenda(request).told(item_id)}


@router.post("/stop")
def stop_ringing(request: Request) -> dict[str, Any]:
    """Stop everything that rings."""
    return {"stopped": [asdict(i) for i in _agenda(request).stop_ringing()]}


@router.post("/snooze")
def snooze(body: Snooze, request: Request) -> dict[str, Any]:
    """Stop what rings, and ring again later."""
    agenda = _agenda(request)
    return {"snoozed": [asdict(i) for i in _try(lambda: agenda.snooze(body.minutes))]}


@router.post("/lists/add")
def list_add(body: ListEntries, request: Request) -> dict[str, Any]:
    """Add entries to a list (made if it isn't there)."""
    agenda = _agenda(request)
    _try(lambda: agenda.list_add(body.name, body.entries))
    return agenda.public()


@router.post("/lists/remove")
def list_remove(body: ListEntry, request: Request) -> dict[str, Any]:
    """Take an entry off a list, or delete the whole list."""
    agenda = _agenda(request)
    entry = body.entry
    done = _try(
        lambda: agenda.list_delete(body.name)
        if entry is None
        else agenda.list_remove(body.name, entry)
    )
    if not done:
        raise HTTPException(status_code=404, detail="It isn't there any more")
    return agenda.public()


@router.delete("/{what}")
def clear(what: Literal["items", "lists"], request: Request) -> dict[str, Any]:
    """Delete all timers, alarms and reminders, or all lists."""
    _agenda(request).clear(what)
    return _agenda(request).public()
