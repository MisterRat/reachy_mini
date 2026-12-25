"""Timers, alarms, reminders and lists, kept by the robot itself.

The robot keeps the time, not the AI and not an app: a timer rings with the
conversation app closed, the AI server off or no internet. Apps set things and
speak about them through ``/api/agenda``; this module rings.

Kept in ``~/.config/reachy_mini/agenda.json`` (``REACHY_MINI_AGENDA_FILE`` to
move it), readable only by the robot's user. A timer or one-time reminder is
deleted once it has been heard or stopped; repeating ones and lists stay until
deleted.

* **timer**: so many seconds from now. Measured with a steady clock, so the
  robot setting its own clock doesn't shorten or stretch it.
* **alarm**: rings at a time, once or on chosen days, until stopped.
* **reminder**: chimes a few times at a time, once or on chosen days.

Something due while the robot was off is *missed*: it doesn't ring late, but
stays listed until an app has told someone (at most a week). A repeating one
carries on whatever happens to the one that was missed. A ringing robot stops when an
antenna is touched (see ``TouchDetector``), or by ``stop()``.
"""

from __future__ import annotations

import json
import logging
import math
import os
import struct
import tempfile
import threading
import time
import uuid
import wave
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

AGENDA_FILE_ENV = "REACHY_MINI_AGENDA_FILE"
DEFAULT_AGENDA_FILE = Path("~/.config/reachy_mini/agenda.json")

KINDS = ("timer", "alarm", "reminder")
MAX_ITEMS = 100
MAX_LISTS = 50
MAX_ENTRIES = 300
MAX_TEXT = 200
MAX_TIMER_S = 7 * 24 * 3600
MAX_AHEAD_S = 5 * 366 * 24 * 3600
# Later than this: the robot was off (or its clock wrong), and ringing now would only confuse.
MISSED_AFTER_S = 300.0
KEEP_MISSED_S = 7 * 24 * 3600
# How long each kind rings, and the seconds between two chimes.
RING_FOR_S = {"timer": 120.0, "alarm": 600.0, "reminder": 45.0}
CHIME_EVERY_S = {"timer": 5.0, "alarm": 5.0, "reminder": 20.0}
TICK_S = 0.1


class AgendaError(ValueError):
    """A request that can't be done; the message is meant for the user."""


@dataclass
class Item:
    """One timer, alarm or reminder."""

    id: str
    kind: str
    label: str
    due: float  # epoch seconds
    created: float
    state: str = "waiting"  # waiting | ringing | missed
    days: list[int] = field(
        default_factory=list
    )  # repeats on these days, Monday = 0; [] = once
    time: str = ""  # "07:00", for a repeating one
    tz: str = ""  # its time zone, for a repeating one
    rang_at: float = 0.0
    told: bool = False  # an app has spoken about it
    of: str = ""  # a missed one's repeating item, which goes on by itself


def _text(value: str, what: str) -> str:
    text = " ".join(str(value).split())
    if len(text) > MAX_TEXT:
        raise AgendaError(f"{what} is too long (at most {MAX_TEXT} characters).")
    return text


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as e:
        raise AgendaError(f"Unknown time zone {name!r}.") from e


def next_due(days: list[int], at: str, tz: str, after: float) -> float:
    """Return the next time it is *at* o'clock on one of *days* in *tz*, later than *after*."""
    zone = _zone(tz)
    hour, minute = (int(p) for p in at.split(":"))
    day = datetime.fromtimestamp(after, zone).date()
    for ahead in range(9):
        date = day + timedelta(days=ahead)
        if date.weekday() not in days:
            continue
        due = datetime(
            date.year, date.month, date.day, hour, minute, tzinfo=zone
        ).timestamp()
        if due > after:
            return due
    raise AgendaError("Choose at least one day.")


# ---------------------------------------------------------------- touch


class TouchDetector:
    """Tells a hand on an antenna from the antennas' own movements.

    With the motors on, a touch is an antenna held away from where the motors
    want it; with them off, one moved from where it rested. It must last a
    few polls, so a quick move of the robot's own is no touch.
    """

    def __init__(self, threshold: float = 0.26, polls: int = 3) -> None:
        """Set how far (radians) and for how many polls in a row."""
        self._threshold, self._polls = threshold, polls
        self._rest: Optional[tuple[float, float]] = None
        self._motors: Optional[bool] = None
        self._away = 0

    def update(self, present: Any, target: Any, motors_on: bool) -> bool:
        """Take one reading; True when it's a touch."""
        try:
            now = (float(present[0]), float(present[1]))
            wanted = (float(target[0]), float(target[1])) if motors_on else None
        except (IndexError, TypeError, ValueError):
            self._away = 0
            return False
        if motors_on != self._motors:
            self._motors, self._rest, self._away = motors_on, now, 0
            return False
        reference = wanted or self._rest or now
        far = max(abs(a - b) for a, b in zip(now, reference)) >= self._threshold
        self._away = self._away + 1 if far else 0
        return self._away >= self._polls


# ---------------------------------------------------------------- chimes


def _write_chime(
    path: Path, notes: list[tuple[float, float]], rate: int = 24000
) -> None:
    """Write a soft bell melody: (frequency, seconds) per note."""
    samples: list[int] = []
    for frequency, seconds in notes:
        for i in range(int(rate * seconds)):
            t = i / rate
            attack = min(1.0, t / 0.008)
            tone = math.sin(2 * math.pi * frequency * t) + 0.3 * math.sin(
                4 * math.pi * frequency * t
            )
            samples.append(int(15000 * attack * math.exp(-5.0 * t / seconds) * tone))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))


CHIMES = {
    "timer": [(880.0, 0.18), (880.0, 0.18), (1174.7, 0.6)],
    "alarm": [(659.3, 0.25), (784.0, 0.25), (987.8, 0.25), (1318.5, 0.8)],
    "reminder": [(784.0, 0.3), (1046.5, 0.8)],
}


# ---------------------------------------------------------------- the agenda


class Agenda:
    """Keeps the items and lists, and rings (see the module docstring)."""

    def __init__(
        self,
        get_backend: Callable[[], Any],
        clock: Callable[[], float] = time.time,
        steady: Callable[[], float] = time.monotonic,
        file: Optional[Path] = None,
    ) -> None:
        """Load what was kept; call start() to ring."""
        self._get_backend = get_backend
        self._clock, self._steady = clock, steady
        self._file = (
            file
            or Path(os.environ.get(AGENDA_FILE_ENV) or DEFAULT_AGENDA_FILE).expanduser()
        )
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._items: list[Item] = []
        self._lists: dict[str, list[dict[str, str]]] = {}
        self._timer_ends: dict[str, float] = {}  # item id -> steady-clock time
        self._ring_started: dict[str, float] = {}
        self._next_chime = 0.0
        self._touch: Optional[TouchDetector] = None
        self._stopped_at = -math.inf
        self._chime_dir: Optional[Path] = None
        self.revision = (
            0  # goes up with every change: apps see at a glance whether to look again
        )
        self._load()

    # ------------------------------------------------------------ keeping

    def _load(self) -> None:
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            logger.warning("Unreadable agenda %s: %s", self._file, e)
            self._set_aside()
            return
        try:
            names = {f.name for f in fields(Item)}
            self._items = [
                Item(**{k: v for k, v in raw.items() if k in names})
                for raw in data.get("items", [])
            ]
            self._lists = {
                str(name): [
                    {"id": str(e["id"]), "text": str(e["text"])} for e in entries
                ]
                for name, entries in data.get("lists", {}).items()
            }
        except (AttributeError, KeyError, TypeError) as e:
            logger.warning("Unusable agenda %s: %s", self._file, e)
            self._items, self._lists = [], {}
            self._set_aside()
            return
        for item in self._items:
            if (
                item.state == "ringing"
            ):  # the robot software restarted while it rang: ring again, or missed
                item.state = "waiting"

    def _set_aside(self) -> None:
        """Keep a file we can't read instead of writing over someone's lists."""
        try:
            os.replace(self._file, self._file.with_suffix(".unreadable.json"))
        except OSError:
            pass

    def _save(self) -> None:
        """Write everything to disk (the lock is held)."""
        self.revision += 1
        self._file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._file.with_suffix(".tmp")
        text = json.dumps(
            {"items": [asdict(i) for i in self._items], "lists": self._lists}, indent=1
        )
        with os.fdopen(
            os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600),
            "w",
            encoding="utf-8",
        ) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())  # the robot may be switched off at any moment
        os.replace(tmp, self._file)

    # ------------------------------------------------------------ items

    def _left(self, item: Item) -> float:
        """Seconds until *item* is due (negative: overdue)."""
        end = self._timer_ends.get(item.id)
        return end - self._steady() if end is not None else item.due - self._clock()

    def public(self) -> dict[str, Any]:
        """Everything, for apps: items soonest first, then the lists."""
        with self._lock:
            items = [
                {**asdict(i), "seconds_left": round(self._left(i))} for i in self._items
            ]
            return {
                "revision": self.revision,
                "items": sorted(items, key=lambda i: i["seconds_left"]),
                "ringing": any(i.state == "ringing" for i in self._items),
                "lists": {
                    name: list(entries) for name, entries in sorted(self._lists.items())
                },
            }

    def add(
        self,
        kind: str,
        label: str = "",
        seconds: Optional[float] = None,
        at: Optional[str] = None,
        days: Optional[list[int]] = None,
        tz: str = "",
    ) -> Item:
        """Add a timer (*seconds*), or an alarm or reminder.

        *at* is "2026-12-24T07:00" for once or "07:00" with *days* (Monday = 0) to
        repeat, both in the time zone *tz*. A reminder may take *seconds* too.
        """
        if kind not in KINDS:
            raise AgendaError(f"Unknown kind {kind!r}: use timer, alarm or reminder.")
        label = _text(label, "The name")
        now = self._clock()
        item = Item(uuid.uuid4().hex[:8], kind, label, 0.0, now)
        ends: Optional[float] = None
        if seconds is not None:
            if at or days:
                raise AgendaError("Give either a length or a time, not both.")
            if not 1 <= seconds <= MAX_TIMER_S:
                raise AgendaError("A timer lasts from 1 second to 7 days.")
            item.due = now + seconds
            ends = self._steady() + seconds
        elif kind == "timer":
            raise AgendaError("How long should the timer be?")
        elif not at:
            raise AgendaError("At what time?")
        elif days:
            item.days = sorted({int(d) for d in days})
            if not all(0 <= d <= 6 for d in item.days):
                raise AgendaError("Days are 0 (Monday) to 6 (Sunday).")
            try:
                clock_time = datetime.strptime(at, "%H:%M")
            except ValueError as e:
                raise AgendaError('A repeating time looks like "07:00".') from e
            item.time, item.tz = clock_time.strftime("%H:%M"), tz
            item.due = next_due(item.days, item.time, tz, now)
        else:
            try:
                when = datetime.fromisoformat(at)
            except ValueError as e:
                raise AgendaError('A time looks like "2026-12-24T07:00".') from e
            if when.tzinfo is None:
                when = when.replace(tzinfo=_zone(tz))
            item.due = when.timestamp()
            if item.due <= now:
                raise AgendaError("That time has already passed.")
            if item.due - now > MAX_AHEAD_S:
                raise AgendaError("That is too far ahead (at most 5 years).")
        with self._lock:
            if len(self._items) >= MAX_ITEMS:
                raise AgendaError(
                    f"There are already {MAX_ITEMS} timers, alarms and reminders."
                )
            self._items.append(item)
            if ends is not None:
                self._timer_ends[item.id] = ends
            self._save()
        return item

    def remove(self, item_id: str) -> bool:
        """Delete an item, ringing or not, repeating or not."""
        with self._lock:
            before = len(self._items)
            self._items = [i for i in self._items if i.id != item_id]
            if len(self._items) == before:
                return False
            self._forget(item_id)
            self._save()
        return True

    def _forget(self, item_id: str) -> None:
        self._timer_ends.pop(item_id, None)
        self._ring_started.pop(item_id, None)

    def _finish(self, item: Item) -> None:
        """Heard or stopped: a repeating item waits for its next time, any other is deleted (lock held)."""
        self._forget(item.id)
        if item.days:
            # From the later of now and its due time: a clock set back never repeats the same one.
            item.due = next_due(
                item.days, item.time, item.tz, max(self._clock(), item.due)
            )
            item.state, item.rang_at, item.told = "waiting", 0.0, False
        else:
            self._items.remove(item)

    def _miss(self, item: Item) -> None:
        """Nobody heard it: keep that to be told later; a repeating item also goes on (lock held)."""
        self._forget(item.id)
        if not item.days:
            item.state = "missed"
            return
        self._items = [
            i for i in self._items if i.of != item.id
        ]  # only its latest miss is worth telling
        self._items.append(
            Item(uuid.uuid4().hex[:8], item.kind, item.label, item.due, item.created, "missed",
                 rang_at=self._clock(), of=item.id)
        )  # fmt: skip
        self._finish(item)

    def stop_ringing(self) -> list[Item]:
        """Stop everything that rings; return what rang."""
        with self._lock:
            rang = [i for i in self._items if i.state == "ringing"]
            for item in rang:
                self._finish(item)
            if rang:
                self._stopped_at = self._steady()
                self._save()
        if rang:
            backend = self._get_backend()
            if backend is not None:
                try:
                    backend.stop_sound()
                except Exception as e:  # noqa: BLE001 - it is stopped anyway: no more chimes
                    logger.debug("stop_sound: %s", e)
        return rang

    def snooze(self, minutes: float = 10) -> list[Item]:
        """Stop what rings and ring again in *minutes*."""
        if not 1 <= minutes <= 180:
            raise AgendaError("Snooze from 1 to 180 minutes.")
        rang = self.stop_ringing()
        return [
            self.add(
                i.kind if i.kind != "timer" else "reminder",
                i.label,
                seconds=minutes * 60,
            )
            for i in rang
        ]

    def told(self, item_id: str) -> bool:
        """Note that an app has spoken about it: a missed item or a reminder is done, the rest rings on until stopped."""
        with self._lock:
            item = next((i for i in self._items if i.id == item_id), None)
            if item is None or item.state == "waiting":
                return False
            item.told = True
            if item.state == "missed" or item.kind == "reminder":
                self._finish(item)
            self._save()
        return True

    @property
    def busy_with_touch(self) -> bool:
        """Whether an antenna touch belongs to the agenda now (or did a moment ago), not to the startup app."""
        with self._lock:
            return (
                any(i.state == "ringing" for i in self._items)
                or self._steady() - self._stopped_at < 3.0
            )

    # ------------------------------------------------------------ lists

    def _list_name(self, name: str) -> str:
        """Return the kept spelling of a list's name, or the name as given."""
        name = _text(name, "The list's name")
        if not name:
            raise AgendaError("Which list?")
        return next((n for n in self._lists if n.casefold() == name.casefold()), name)

    def list_add(self, name: str, texts: list[str]) -> list[dict[str, str]]:
        """Add entries to a list (made if it isn't there); one already on it is not added twice."""
        with self._lock:
            name = self._list_name(name)
            entries = list(self._lists.get(name, []))
            have = {e["text"].casefold() for e in entries}
            for raw in texts:
                text = _text(raw, "That")
                if text and text.casefold() not in have:
                    have.add(text.casefold())
                    entries.append({"id": uuid.uuid4().hex[:8], "text": text})
            if len(entries) > MAX_ENTRIES:
                raise AgendaError(f"A list holds at most {MAX_ENTRIES} entries.")
            if name not in self._lists and len(self._lists) >= MAX_LISTS:
                raise AgendaError(f"There are already {MAX_LISTS} lists.")
            self._lists[name] = entries
            self._save()
            return list(entries)

    def list_remove(self, name: str, entry: str) -> bool:
        """Take an entry off a list, by id or by its words."""
        with self._lock:
            name = self._list_name(name)
            entries = self._lists.get(name, [])
            wanted = " ".join(entry.split()).casefold()
            kept = [
                e
                for e in entries
                if e["id"] != entry and e["text"].casefold() != wanted
            ]
            if len(kept) == len(entries):
                return False
            self._lists[name] = kept
            self._save()
            return True

    def list_delete(self, name: str) -> bool:
        """Delete a whole list."""
        with self._lock:
            if self._lists.pop(self._list_name(name), None) is None:
                return False
            self._save()
            return True

    def clear(self, what: str) -> None:
        """Delete all "items" or all "lists"."""
        with self._lock:
            if what == "items":
                self._items = []
                self._timer_ends.clear()
                self._ring_started.clear()
            elif what == "lists":
                self._lists = {}
            else:
                raise AgendaError('Clear "items" or "lists".')
            self._save()

    # ------------------------------------------------------------ ringing

    def start(self) -> None:
        """Start the clock's thread."""
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="agenda", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the clock's thread."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        self._thread = None

    def _run(self) -> None:
        while not self._stop.wait(TICK_S):
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - one bad moment must never stop the clock
                logger.exception("Agenda tick failed")

    def tick(self) -> None:
        """Do what is due now (called ten times a second)."""
        with self._lock:
            now = self._steady()
            changed = False
            for item in list(self._items):
                if item.state == "waiting":
                    late = -self._left(item)
                    if late > MISSED_AFTER_S:
                        self._miss(item)
                        changed = True
                    elif late >= 0:
                        item.state, item.rang_at = "ringing", self._clock()
                        self._ring_started[item.id] = self._next_chime = now
                        logger.info("Agenda: a %s rings", item.kind)
                        changed = True
                elif (
                    item.state == "ringing"
                    and now - self._ring_started.get(item.id, now)
                    >= RING_FOR_S[item.kind]
                ):
                    # Nobody stopped it. If an app said it, that will do; otherwise it is told later.
                    if item.told:
                        self._finish(item)
                    else:
                        self._miss(item)
                    changed = True
                elif (
                    item.state == "missed" and self._clock() - item.due > KEEP_MISSED_S
                ):
                    self._items.remove(item)
                    changed = True
            if changed:
                self._save()
            ringing = [i.kind for i in self._items if i.state == "ringing"]
        if not ringing:
            self._touch = None
            return
        backend = self._get_backend()
        if backend is None:
            return
        if self._touched(backend):
            logger.info("Agenda: stopped by an antenna touch")
            self.stop_ringing()
            return
        if now >= self._next_chime:
            kind = min(ringing, key=lambda k: CHIME_EVERY_S[k])
            self._next_chime = now + CHIME_EVERY_S[kind]
            self._chime(backend, kind)

    def _touched(self, backend: Any) -> bool:
        from reachy_mini.io.protocol import MotorControlMode

        if self._touch is None:
            self._touch = TouchDetector()
        present = getattr(backend, "current_antenna_joint_positions", None)
        target = getattr(backend, "target_antenna_joint_positions", None)
        motors_on = backend.get_motor_control_mode() != MotorControlMode.Disabled
        return self._touch.update(present, target, motors_on)

    def _chime(self, backend: Any, kind: str) -> None:
        try:
            if self._chime_dir is None:
                folder = Path(tempfile.mkdtemp(prefix="reachy-chimes-"))
                for name, notes in CHIMES.items():
                    _write_chime(folder / f"{name}.wav", notes)
                self._chime_dir = folder
            if backend.play_sound(str(self._chime_dir / f"{kind}.wav")) is False:
                self._chime_dir = (
                    None  # cleaned away from the temporary folder: made again next time
                )
        except Exception as e:  # noqa: BLE001 - no sound now; it still counts as ringing, and is told
            logger.warning("Agenda: couldn't play the chime: %s", e)
