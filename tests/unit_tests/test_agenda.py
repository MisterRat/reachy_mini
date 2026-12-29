"""The robot's timers, alarms, reminders and lists."""

from __future__ import annotations

import json
import os
import wave
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from reachy_mini.daemon.agenda import (
    MISSED_AFTER_S,
    Agenda,
    AgendaError,
    TouchDetector,
    next_due,
)
from reachy_mini.daemon.app.routers import agenda as agenda_router
from reachy_mini.io.protocol import MotorControlMode

PARIS = "Europe/Paris"


class Backend:
    def __init__(self) -> None:
        self.played: list[str] = []
        self.stopped = 0
        self.mode = MotorControlMode.Enabled
        self.current_antenna_joint_positions = [0.0, 0.0]
        self.target_antenna_joint_positions = [0.0, 0.0]

    def play_sound(self, file: str) -> bool:
        assert wave.open(file).getnframes() > 1000
        self.played.append(Path(file).stem)
        return True

    def stop_sound(self) -> None:
        self.stopped += 1

    def get_motor_control_mode(self) -> MotorControlMode:
        return self.mode


class World:
    """A robot whose two clocks the test moves."""

    def __init__(self, tmp_path: Path) -> None:
        self.wall = datetime(
            2026, 12, 23, 6, 0, tzinfo=ZoneInfo(PARIS)
        ).timestamp()  # a Wednesday
        self.steady = 500.0
        self.file = tmp_path / "agenda.json"
        self.backend = Backend()
        self.boot()

    def boot(self) -> None:
        self.agenda = Agenda(
            lambda: self.backend, lambda: self.wall, lambda: self.steady, self.file
        )

    def wait(self, seconds: float, step: float = 0.5) -> None:
        for _ in range(int(seconds / step)):
            self.wall += step
            self.steady += step
            self.agenda.tick()

    def items(self) -> list[dict]:
        return self.agenda.public()["items"]


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_timer_rings_until_stopped_then_is_gone(world: World) -> None:
    world.agenda.add("timer", " the  pasta ", seconds=60)
    world.wait(59)
    assert world.backend.played == [] and world.items()[0]["seconds_left"] == 1
    world.wait(12)
    assert world.backend.played == ["timer"] * 3
    assert [i.label for i in world.agenda.stop_ringing()] == ["the pasta"]
    world.wait(20)
    assert (
        world.items() == []
        and len(world.backend.played) == 3
        and world.backend.stopped == 1
    )
    assert "pasta" not in world.file.read_text()


def test_timer_ignores_the_robot_setting_its_clock(world: World) -> None:
    world.agenda.add("timer", seconds=60)
    world.wall += 7200  # the time server answered
    world.wait(50)
    assert world.backend.played == []
    world.wait(11)
    assert world.backend.played


def test_twenty_timers_across_restarts(world: World) -> None:
    for n in range(20):
        world.agenda.add("timer", f"t{n}", seconds=30 * (n + 1))
    heard = []
    for _ in range(25):
        world.wait(30)
        heard += [i.label for i in world.agenda.stop_ringing()]
        world.boot()  # the robot software restarts every 30 seconds
    assert heard == [f"t{n}" for n in range(20)]


def test_due_while_off_is_missed_and_told_once(world: World) -> None:
    world.agenda.add("reminder", "call the garage", at="2026-12-23T07:00", tz=PARIS)
    world.wall += 4 * 3600
    world.boot()
    world.wait(5)
    assert world.backend.played == []
    item = world.items()[0]
    assert item["state"] == "missed" and world.agenda.told(item["id"])
    assert world.items() == [] and not world.agenda.told(item["id"])


def test_a_short_restart_still_rings(world: World) -> None:
    world.agenda.add("alarm", at="2026-12-23T06:01", tz=PARIS)
    world.wall += MISSED_AFTER_S  # 4 minutes late
    world.boot()
    world.wait(1)
    assert world.backend.played == ["alarm"]


def test_repeating_alarm_goes_on_even_if_nobody_hears_it(world: World) -> None:
    world.agenda.add("alarm", "up", at="07:00", days=[0, 1, 2, 3, 4], tz=PARIS)
    due = []
    for _ in range(7 * 24 * 60):  # a week, a minute at a time, nobody home
        world.wall += 60
        world.steady += 60
        world.agenda.tick()
        due += [
            i["due"]
            for i in world.items()
            if i["state"] == "ringing" and i["due"] not in due
        ]
    names = [
        datetime.fromtimestamp(d, ZoneInfo(PARIS)).strftime("%a %H:%M") for d in due
    ]
    assert names == ["Wed 07:00", "Thu 07:00", "Fri 07:00", "Mon 07:00", "Tue 07:00"]
    states = [i["state"] for i in world.items()]
    assert sorted(states) == ["missed", "waiting"]  # one miss to tell, not five


def test_reminder_is_done_once_told_and_alarm_rings_on(world: World) -> None:
    world.agenda.add("reminder", "bins", seconds=5)
    world.agenda.add("alarm", "up", at="2026-12-23T06:00:05", tz=PARIS)
    world.wait(6)
    ids = {i["kind"]: i["id"] for i in world.items()}
    assert world.agenda.told(ids["reminder"]) and world.agenda.told(ids["alarm"])
    assert [i["kind"] for i in world.items()] == ["alarm"]
    world.wait(600)
    assert world.items() == []  # told, and rang its ten minutes


def test_missed_ones_are_forgotten_after_a_week(world: World) -> None:
    world.agenda.add("timer", seconds=5)
    world.wait(130)
    assert world.items()[0]["state"] == "missed"
    world.wall += 8 * 24 * 3600
    world.agenda.tick()
    assert world.items() == []


def test_snooze(world: World) -> None:
    world.agenda.add("alarm", "up", at="07:00", days=[2], tz=PARIS)
    world.wait(3601, step=1)
    assert world.agenda.snooze(9)[0].label == "up"
    left = [i["seconds_left"] for i in world.items()]
    assert left[0] == 540 and left[1] > 6 * 24 * 3600


def test_daylight_saving() -> None:
    def at(*when: int) -> float:
        return datetime(*when, tzinfo=ZoneInfo(PARIS)).timestamp()

    everyday = list(range(7))
    assert next_due(everyday, "07:00", PARIS, at(2027, 3, 27, 8)) == at(
        2027, 3, 28, 7
    )  # 22 hours later
    assert next_due(everyday, "07:00", PARIS, at(2027, 3, 28, 7)) == at(2027, 3, 29, 7)


@pytest.mark.parametrize(
    "wrong",
    [
        {"kind": "timer"},
        {"kind": "timer", "seconds": 0},
        {"kind": "timer", "seconds": float("nan")},
        {"kind": "alarm"},
        {"kind": "alarm", "at": "2020-01-01T07:00", "tz": PARIS},
        {"kind": "alarm", "at": "soon", "tz": PARIS},
        {"kind": "alarm", "at": "07:00", "days": [7], "tz": PARIS},
        {"kind": "alarm", "at": "7 am", "days": [1], "tz": PARIS},
        {"kind": "alarm", "at": "07:00", "days": [1], "tz": "Mars/Olympus"},
        {"kind": "egg", "seconds": 5},
        {"kind": "timer", "seconds": 5, "label": "x" * 201},
    ],
)
def test_mistakes_are_refused(world: World, wrong: dict) -> None:
    with pytest.raises(AgendaError):
        world.agenda.add(**wrong)
    assert world.items() == []


def test_touch() -> None:
    detector = TouchDetector()
    assert not any(detector.update([0.02, 0.0], [0.0, 0.0], True) for _ in range(20))
    for step in range(20):  # the robot swings its antennas, lagging a little behind
        assert not detector.update([step * 0.1 - 0.2, 0.0], [step * 0.1, 0.0], True)
    assert [detector.update([2.6, 0.0], [2.0, 0.0], True) for _ in range(3)] == [
        False,
        False,
        True,
    ]
    # Asleep, motors off: from where it rested.
    assert not detector.update([3.0, -3.0], [0.0, 0.0], False)
    assert not detector.update([3.0, -3.0], [0.0, 0.0], False)
    assert [detector.update([2.4, -3.0], [0.0, 0.0], False) for _ in range(3)] == [
        False,
        False,
        True,
    ]
    assert not detector.update(None, None, True)


def test_touch_stops_the_ringing(world: World) -> None:
    world.agenda.add("alarm", at="2026-12-23T06:00:01", tz=PARIS)
    world.wait(3)
    assert world.agenda.busy_with_touch
    world.backend.current_antenna_joint_positions = [0.6, 0.0]
    world.wait(3)
    assert world.items() == [] and world.agenda.busy_with_touch
    world.wait(3)
    assert not world.agenda.busy_with_touch


def test_lists_are_kept(world: World) -> None:
    world.agenda.list_add("Shopping", ["milk", " Eggs ", "Milk"])
    entries = world.agenda.list_add("shopping", ["bread"])
    assert [e["text"] for e in entries] == ["milk", "Eggs", "bread"]
    assert world.agenda.list_remove(
        "SHOPPING", "eggs"
    ) and not world.agenda.list_remove("shopping", "eggs")
    world.boot()
    assert [e["text"] for e in world.agenda.public()["lists"]["Shopping"]] == [
        "milk",
        "bread",
    ]
    assert os.stat(world.file).st_mode & 0o077 == 0
    assert world.agenda.list_delete("shopping") and world.agenda.public()["lists"] == {}


def test_a_damaged_file_is_set_aside(world: World) -> None:
    world.file.write_text('{"items": [{"id": 1}], "lists": {}}')
    world.boot()
    assert world.items() == []
    world.agenda.list_add("a", ["b"])
    assert json.loads(world.file.with_suffix(".unreadable.json").read_text())["items"]


def test_api(world: World) -> None:
    app = FastAPI()
    app.include_router(agenda_router.router, prefix="/api")
    app.state.daemon = SimpleNamespace(agenda=world.agenda)
    api = TestClient(app)
    made = api.post(
        "/api/agenda/items", json={"kind": "timer", "label": "tea", "seconds": 2}
    ).json()
    assert api.post("/api/agenda/items", json={"kind": "timer"}).status_code == 400
    world.wait(3)
    assert api.get("/api/agenda").json()["ringing"] is True
    assert api.post(f"/api/agenda/items/{made['id']}/told").json() == {"ok": True}
    assert (
        api.post("/api/agenda/snooze", json={"minutes": 5}).json()["snoozed"][0][
            "label"
        ]
        == "tea"
    )
    assert api.post("/api/agenda/stop").json() == {"stopped": []}
    assert api.post(
        "/api/agenda/lists/add", json={"name": "x", "entries": ["y"]}
    ).json()["lists"]["x"]
    assert (
        api.post(
            "/api/agenda/lists/remove", json={"name": "x", "entry": "z"}
        ).status_code
        == 404
    )
    assert (
        api.post("/api/agenda/lists/remove", json={"name": "x"}).json()["lists"] == {}
    )
    assert api.delete("/api/agenda/items").json()["items"] == []
    assert api.delete("/api/agenda/items/nope").status_code == 404
