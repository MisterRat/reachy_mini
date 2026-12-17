"""Idle behaviours: small, lifelike movements while nobody is using the robot.

Off by default. Every part is an option, stored in
``~/.config/reachy_mini/idle.json`` (``REACHY_MINI_IDLE_FILE`` to move it) and
changed through ``GET``/``PUT /api/idle`` (Reachy Mini Local Studio has the
switches).

The robot only idles when all of these hold:

* idle behaviours are switched on, with at least one behaviour chosen;
* the robot is awake (motors on, not resting at the sleep pose) - idling never
  wakes a sleeping robot;
* no app or remote session holds the robot, no move is playing and head
  tracking is off;
* nobody has commanded the robot for ``start_after_s`` seconds (any client:
  REST, WebSocket, WebRTC, apps).

The moment anyone else commands the robot, idling stops without touching the
pose they asked for, and waits for the next quiet spell. With a time limit,
idling stops after that many minutes and only starts again after someone uses
the robot. Switching idle off mid-movement glides back to the resting pose.

With *moves* on, the robot also plays a dance or another move that isn't a
feeling now and then (from Pollen's dances library, and the dances, waiting and
knocking moves of the emotions library; see ``idle_move_choices``). Feelings
stay for apps and the AI to use.

Battery-aware options are for later: Pollen's hardware does not report the
battery level today.
"""

from __future__ import annotations

import json
import logging
import math
import os
import random
import re
import threading
import time
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
import numpy.typing as npt

from reachy_mini.utils import create_head_pose

logger = logging.getLogger(__name__)

Array = npt.NDArray[np.float64]

IDLE_FILE_ENV = "REACHY_MINI_IDLE_FILE"
DEFAULT_IDLE_FILE = Path("~/.config/reachy_mini/idle.json")

PACES = ("calm", "normal", "lively")
# Seconds between glances / antenna twitches, per pace: (min, max).
_GLANCE_GAP = {"calm": (18.0, 35.0), "normal": (8.0, 18.0), "lively": (4.0, 9.0)}
_TWITCH_GAP = {"calm": (20.0, 40.0), "normal": (10.0, 22.0), "lively": (5.0, 11.0)}
# Seconds between idle moves (dances and the like), per pace.
_MOVE_GAP = {"calm": (240.0, 480.0), "normal": (120.0, 240.0), "lively": (45.0, 90.0)}

DANCES_DATASET = "pollen-robotics/reachy-mini-dances-library"
EMOTIONS_DATASET = "pollen-robotics/reachy-mini-emotions-library"
# Moves of the emotions library that aren't feelings and suit idling.
_IDLE_FROM_EMOTIONS = ("dance", "waiting", "toc-toc-toc")

TICK_S = 0.04  # 25 Hz while active
_SLEEPY_TICK_S = 0.25  # while off or waiting on the robot
_EASE_S = 1.5  # ramp in/out of the motion


@dataclass
class IdleSettings:
    """What the robot does when idle (all off until switched on)."""

    enabled: bool = False
    breathing: bool = True
    look_around: bool = True
    antennas: bool = True
    moves: bool = False  # a dance or another non-feeling move now and then
    pace: str = "normal"
    start_after_s: int = 30
    time_limit_min: int = 0  # 0: no limit

    def cleaned(self) -> "IdleSettings":
        """Return a copy with every value in range."""
        return IdleSettings(
            enabled=bool(self.enabled),
            breathing=bool(self.breathing),
            look_around=bool(self.look_around),
            antennas=bool(self.antennas),
            moves=bool(self.moves),
            pace=self.pace if self.pace in PACES else "normal",
            start_after_s=int(min(max(int(self.start_after_s), 5), 3600)),
            time_limit_min=int(min(max(int(self.time_limit_min), 0), 1440)),
        )

    @property
    def any_behaviour(self) -> bool:
        """Whether at least one behaviour is chosen."""
        return self.breathing or self.look_around or self.antennas or self.moves

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "IdleSettings":
        """Build settings from saved or posted JSON, ignoring unknown keys."""
        names = {f.name for f in fields(cls)}
        known = {k: v for k, v in data.items() if k in names}
        try:
            return cls(**known).cleaned()
        except (TypeError, ValueError):
            return cls()


def move_group(name: str) -> str:
    """Return a move's name without its take number: "dance2" -> "dance"."""
    return re.sub(r"[_-]?\d+$", "", name.lower())


def idle_move_choices(dataset: str, names: list[str]) -> list[str]:
    """Return the moves of a library that suit idling: every dance, and the non-feeling moves."""
    if dataset == DANCES_DATASET:
        return sorted(names)
    if dataset == EMOTIONS_DATASET:
        return sorted(n for n in names if move_group(n) in _IDLE_FROM_EMOTIONS)
    return []


def idle_file() -> Path:
    """Path of the idle settings file."""
    return Path(os.environ.get(IDLE_FILE_ENV) or DEFAULT_IDLE_FILE).expanduser()


def load_settings() -> IdleSettings:
    """Load the saved settings, or the defaults (off)."""
    try:
        data = json.loads(idle_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return IdleSettings()
    except (OSError, ValueError) as e:
        logger.warning("Ignoring unreadable idle settings %s: %s", idle_file(), e)
        return IdleSettings()
    return IdleSettings.from_dict(data) if isinstance(data, dict) else IdleSettings()


def save_settings(settings: IdleSettings) -> None:
    """Write the settings atomically."""
    path = idle_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _min_jerk(u: float) -> float:
    u = min(max(u, 0.0), 1.0)
    return u * u * u * (10 - 15 * u + 6 * u * u)


class _Gesture:
    """Out to an offset, hold, back to zero."""

    def __init__(
        self,
        start: float,
        target: Array,
        out_s: float,
        hold_s: float,
        back_s: float,
    ):
        self.start = start
        self.target = target
        self.out_s, self.hold_s, self.back_s = out_s, hold_s, back_s

    @property
    def end(self) -> float:
        return self.start + self.out_s + self.hold_s + self.back_s

    def value(self, now: float) -> Array:
        t = now - self.start
        if t <= 0 or t >= self.out_s + self.hold_s + self.back_s:
            return np.zeros_like(self.target)
        if t < self.out_s:
            return self.target * _min_jerk(t / self.out_s)
        if t < self.out_s + self.hold_s:
            return self.target
        return self.target * (
            1 - _min_jerk((t - self.out_s - self.hold_s) / self.back_s)
        )


class IdleEngine:
    """Runs the idle behaviours on a background thread (see the module docstring)."""

    def __init__(
        self,
        get_backend: Callable[[], Any],
        slot_free: Callable[[], bool],
        rng: Optional[random.Random] = None,
        clock: Callable[[], float] = time.monotonic,
        play_move: Optional[Callable[[random.Random], Optional[str]]] = None,
    ) -> None:
        """Set up the engine; call start() to run it.

        *play_move* plays one idle move chosen with the given random source and
        returns when it ends (its name, or None when none could be played).
        """
        self._get_backend = get_backend
        self._play_move = play_move
        self._slot_free = slot_free
        self._rng = rng or random.Random()
        self._clock = clock
        self._settings = load_settings()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._reset_state()

    # ------------------------------------------------------------ public

    def start(self) -> None:
        """Start the background thread."""
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="idle-behaviours", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop the background thread."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        self._thread = None

    @property
    def settings(self) -> IdleSettings:
        """Current settings."""
        with self._lock:
            return self._settings

    def update(self, settings: IdleSettings) -> IdleSettings:
        """Apply and save new settings."""
        settings = settings.cleaned()
        save_settings(settings)
        with self._lock:
            self._settings = settings
        return settings

    def status(self) -> dict[str, Any]:
        """Report what the robot is doing: state (off/waiting/moving/paused) and why."""
        with self._lock:
            return {"state": self._state, "reason": self._reason}

    # ------------------------------------------------------------ internals

    def _reset_state(self) -> None:
        self._state = "off"
        self._reason = "Idle behaviours are switched off"
        self._moving = False
        self._base_head: Optional[Array] = None
        self._base_ant: Optional[Array] = None
        self._sent_head: Optional[Array] = None
        self._sent_ant: Optional[Array] = None
        self._seen_head: Optional[Array] = None
        self._seen_ant: Optional[Array] = None
        self._last_activity = self._clock()
        self._started = (
            0.0  # easing and breathing start here (again after an idle move)
        )
        self._idle_began = 0.0  # the time limit counts from here
        self._limit_hit = False
        self._stopping_at: Optional[float] = None
        self._glance: Optional[_Gesture] = None
        self._twitch: Optional[_Gesture] = None
        self._next_glance = 0.0
        self._next_twitch = 0.0
        self._next_move = 0.0

    def _set_state(self, state: str, reason: str) -> None:
        with self._lock:
            self._state, self._reason = state, reason

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                delay = self.tick()
            except Exception:  # noqa: BLE001 - never let idling take the daemon down
                logger.exception("Idle behaviours: unexpected error; pausing")
                self._moving = False
                delay = 2.0
            self._stop.wait(delay)

    @staticmethod
    def _same(a: Optional[Array], b: Optional[Array]) -> bool:
        if a is None or b is None:
            return a is None and b is None
        return bool(np.allclose(a, b, atol=1e-6))

    def _targets(self, backend: Any) -> tuple[Optional[Array], Optional[Array]]:
        head = backend.target_head_pose
        ant = backend.target_antenna_joint_positions
        return (
            None if head is None else np.array(head, dtype=float),
            None if ant is None else np.array(ant, dtype=float),
        )

    def _blocked(self, backend: Any) -> Optional[str]:
        """Why the robot can't idle right now (None: it can)."""
        from reachy_mini.io.protocol import MotorControlMode

        if (
            backend.get_motor_control_mode() != MotorControlMode.Enabled
            or backend.is_at_sleep_pose()
        ):
            return "The robot is asleep"
        if not self._slot_free():
            return "An app or remote session is using the robot"
        if getattr(backend, "_tracking_weight", 0.0) > 0:
            return "Head tracking is on"
        return None

    def tick(self) -> float:
        """One step; returns how long to wait before the next one."""
        now = self._clock()
        settings = self.settings
        backend = self._get_backend()

        if backend is None:
            self._moving = False
            self._set_state("paused", "The robot is not running")
            return _SLEEPY_TICK_S

        head, ant = self._targets(backend)

        # Someone else moved the robot since our last command: hand it over untouched.
        if self._moving and not (
            self._same(head, self._sent_head) and self._same(ant, self._sent_ant)
        ):
            self._moving = False
            self._stopping_at = None
            self._last_activity = now
            self._limit_hit = False
        if self._moving and backend.is_move_running:
            self._moving = False
            self._stopping_at = None
            self._last_activity = now
            self._limit_hit = False

        if not self._moving:
            if not (
                self._same(head, self._seen_head) and self._same(ant, self._seen_ant)
            ):
                self._seen_head, self._seen_ant = head, ant
                self._last_activity = now
                self._limit_hit = False
            if backend.is_move_running:
                self._last_activity = now

        if not settings.enabled or not settings.any_behaviour:
            if self._moving:
                return self._glide_home(backend, now, "Switched off")
            self._set_state(
                "off",
                "Idle behaviours are switched off"
                if not settings.enabled
                else "No idle behaviour is chosen",
            )
            return _SLEEPY_TICK_S

        blocked = self._blocked(backend)
        if blocked:
            self._moving = False
            self._stopping_at = None
            self._last_activity = now
            self._set_state("paused", blocked)
            return _SLEEPY_TICK_S

        if self._moving:
            if (
                settings.moves
                and self._play_move is not None
                and now >= self._next_move
                and self._stopping_at is None
                and not (
                    settings.time_limit_min
                    and now - self._idle_began >= settings.time_limit_min * 60
                )
            ):
                return self._idle_move(backend, settings)
            if (
                settings.time_limit_min
                and now - self._idle_began >= settings.time_limit_min * 60
            ):
                self._limit_hit = True
                return self._glide_home(
                    backend,
                    now,
                    "Time limit reached; waits until someone uses the robot",
                )
            self._step(backend, now, settings)
            self._set_state("moving", "Idling")
            return TICK_S

        if self._limit_hit:
            self._set_state(
                "waiting", "Time limit reached; waits until someone uses the robot"
            )
            return _SLEEPY_TICK_S

        quiet = now - self._last_activity
        if quiet < settings.start_after_s or head is None or ant is None:
            left = max(0, math.ceil(settings.start_after_s - quiet))
            self._set_state("waiting", f"Starts after {left} s without commands")
            return _SLEEPY_TICK_S

        # Begin: idle around wherever the robot is resting.
        self._moving = True
        self._stopping_at = None
        self._base_head, self._base_ant = head.copy(), ant.copy()
        self._started = self._idle_began = now
        self._glance = self._twitch = None
        self._next_glance = now + self._rng.uniform(2.0, 5.0)
        self._next_twitch = now + self._rng.uniform(3.0, 6.0)
        self._next_move = now + self._rng.uniform(*_MOVE_GAP[settings.pace]) / 2
        logger.info("Idle behaviours: starting")
        self._step(backend, now, settings)
        self._set_state("moving", "Idling")
        return TICK_S

    def _idle_move(self, backend: Any, settings: IdleSettings) -> float:
        """Play one idle move (blocks until it ends), then go on idling from where it left the robot."""
        assert self._play_move is not None
        self._set_state("moving", "Playing an idle move")
        try:
            name = self._play_move(self._rng)
        except Exception as e:  # noqa: BLE001 - a broken library must not stop idling
            logger.warning("Idle behaviours: idle move failed: %s", e)
            name = None
        now = self._clock()
        self._next_move = now + self._rng.uniform(*_MOVE_GAP[settings.pace])
        if name:
            logger.info("Idle behaviours: played %s", name)
        head, ant = self._targets(backend)
        if head is None or ant is None:
            self._moving = False
            return _SLEEPY_TICK_S
        # Our own move: carry on idling around the pose it ended in.
        self._base_head, self._base_ant = head.copy(), ant.copy()
        self._sent_head, self._sent_ant = head, ant
        self._glance = self._twitch = None
        self._started = now
        return TICK_S

    def _glide_home(self, backend: Any, now: float, reason: str) -> float:
        """Ease the offsets back to zero, then stop."""
        if self._stopping_at is None:
            self._stopping_at = now
        k = 1 - _min_jerk((now - self._stopping_at) / _EASE_S)
        if k <= 0:
            assert self._base_head is not None and self._base_ant is not None
            self._send(backend, self._base_head, self._base_ant)
            self._moving = False
            self._stopping_at = None
            self._seen_head, self._seen_ant = self._sent_head, self._sent_ant
            state = "waiting" if self._limit_hit else "off"
            self._set_state(
                state, reason if self._limit_hit else "Idle behaviours are switched off"
            )
            return _SLEEPY_TICK_S
        self._step(backend, now, self.settings, scale=k)
        self._set_state("moving", "Stopping")
        return TICK_S

    def _step(
        self, backend: Any, now: float, s: IdleSettings, scale: float = 1.0
    ) -> None:
        assert self._base_head is not None and self._base_ant is not None
        t = now - self._started
        scale *= _min_jerk(t / _EASE_S)
        z = pitch = 0.0
        ant: Array = np.zeros(2)
        if s.breathing:
            phase = 2 * math.pi * t / 5.0
            z += 0.003 * math.sin(phase)
            pitch += 1.2 * math.sin(phase - 0.6)
            ant += 0.05 * math.sin(phase + 0.8)
        yaw = roll = 0.0
        if s.look_around:
            if (
                self._glance is None
                and now >= self._next_glance
                and self._stopping_at is None
            ):
                target = np.array(
                    [
                        self._rng.uniform(-22, 22),
                        self._rng.uniform(-7, 9),
                        self._rng.uniform(-6, 6),
                    ]
                )
                self._glance = _Gesture(
                    now,
                    target,
                    self._rng.uniform(1.0, 1.6),
                    self._rng.uniform(1.0, 3.0),
                    self._rng.uniform(1.2, 1.8),
                )
            if self._glance is not None:
                yaw, gpitch, roll = self._glance.value(now)
                pitch += gpitch
                if now >= self._glance.end:
                    self._glance = None
                    self._next_glance = now + self._rng.uniform(*_GLANCE_GAP[s.pace])
        if s.antennas:
            if (
                self._twitch is None
                and now >= self._next_twitch
                and self._stopping_at is None
            ):
                a = self._rng.uniform(0.2, 0.4)
                target = (
                    np.array([a, -a])
                    if self._rng.random() < 0.5
                    else np.array([a, a]) * self._rng.choice((-1, 1))
                )
                self._twitch = _Gesture(
                    now, target, 0.25, self._rng.uniform(0.1, 0.4), 0.45
                )
            if self._twitch is not None:
                ant = ant + self._twitch.value(now)
                if now >= self._twitch.end:
                    self._twitch = None
                    self._next_twitch = now + self._rng.uniform(*_TWITCH_GAP[s.pace])
        offset = create_head_pose(
            z=z * scale,
            roll=roll * scale,
            pitch=pitch * scale,
            yaw=yaw * scale,
            degrees=True,
        )
        head = self._base_head @ offset
        self._send(backend, head, self._base_ant + ant * scale)

    def _send(self, backend: Any, head: Array, ant: Array) -> None:
        backend.set_target(head=head, antennas=ant)
        # Read back what the backend now holds, so our own commands never count as "someone else".
        self._sent_head, self._sent_ant = self._targets(backend)
