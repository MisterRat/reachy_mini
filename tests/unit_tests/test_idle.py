"""Idle behaviours: when they start, stop and hand the robot back."""

from __future__ import annotations

import json
import random

import numpy as np
import pytest

from reachy_mini.daemon import idle as idle_mod
from reachy_mini.io.protocol import MotorControlMode
from reachy_mini.daemon.idle import IdleEngine, IdleSettings


class FakeBackend:
    def __init__(self) -> None:
        self.target_head_pose = np.eye(4)
        self.target_antenna_joint_positions = np.zeros(2)
        self.mode = MotorControlMode.Enabled
        self.asleep = False
        self.is_move_running = False
        self._tracking_weight = 0.0
        self.sent = 0

    def get_motor_control_mode(self):
        return self.mode

    def is_at_sleep_pose(self):
        return self.asleep

    def set_target(self, head=None, antennas=None, body_yaw=None):
        if head is not None:
            self.target_head_pose = np.array(head)
        if antennas is not None:
            self.target_antenna_joint_positions = np.array(antennas)
        self.sent += 1


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv(idle_mod.IDLE_FILE_ENV, str(tmp_path / "idle.json"))
    backend = FakeBackend()
    clock = Clock()
    free = {"v": True}
    engine = IdleEngine(
        lambda: backend, lambda: free["v"], rng=random.Random(1), clock=clock
    )
    return engine, backend, clock, free, tmp_path


def run(engine, clock, seconds):
    end = clock.t + seconds
    while clock.t < end:
        clock.t += engine.tick()


def test_off_by_default_and_never_moves(setup):
    engine, backend, clock, _, _ = setup
    assert engine.settings.enabled is False
    run(engine, clock, 120)
    assert backend.sent == 0 and engine.status()["state"] == "off"


def test_starts_after_quiet_spell_and_saves_settings(setup):
    engine, backend, clock, _, tmp = setup
    engine.update(IdleSettings(enabled=True, start_after_s=10))
    assert json.loads((tmp / "idle.json").read_text())["enabled"] is True
    run(engine, clock, 8)
    assert backend.sent == 0 and engine.status()["state"] == "waiting"
    run(engine, clock, 10)
    assert backend.sent > 0 and engine.status()["state"] == "moving"
    # Small movements only.
    assert abs(backend.target_head_pose[2, 3]) < 0.01


def test_someone_elses_command_stops_idling_and_is_kept(setup):
    engine, backend, clock, _, _ = setup
    engine.update(IdleSettings(enabled=True, start_after_s=5))
    run(engine, clock, 10)
    assert engine.status()["state"] == "moving"
    theirs = np.eye(4)
    theirs[0, 3] = 0.01
    backend.target_head_pose = theirs.copy()
    sent = backend.sent
    run(engine, clock, 3)
    assert backend.sent == sent, (
        "idle must not touch the robot after someone else moved it"
    )
    assert np.allclose(backend.target_head_pose, theirs)
    assert engine.status()["state"] == "waiting"
    run(engine, clock, 10)
    assert engine.status()["state"] == "moving"


def test_never_wakes_or_fights_apps(setup):
    engine, backend, clock, free, _ = setup
    engine.update(IdleSettings(enabled=True, start_after_s=5))
    backend.mode = MotorControlMode.Disabled
    run(engine, clock, 30)
    assert backend.sent == 0 and "asleep" in engine.status()["reason"]
    backend.mode = MotorControlMode.Enabled
    free["v"] = False
    run(engine, clock, 30)
    assert backend.sent == 0 and "app" in engine.status()["reason"]


def test_time_limit_then_waits_for_use(setup):
    engine, backend, clock, _, _ = setup
    engine.update(IdleSettings(enabled=True, start_after_s=5, time_limit_min=1))
    run(engine, clock, 80)
    assert (
        engine.status()["state"] == "waiting"
        and "Time limit" in engine.status()["reason"]
    )
    assert np.allclose(backend.target_head_pose, np.eye(4), atol=1e-6)
    sent = backend.sent
    run(engine, clock, 60)
    assert backend.sent == sent
    backend.target_head_pose = np.eye(4) * 1.0
    backend.target_head_pose[1, 3] = 0.005  # someone uses the robot
    run(engine, clock, 10)
    assert engine.status()["state"] == "moving"


def test_switching_off_glides_home(setup):
    engine, backend, clock, _, _ = setup
    engine.update(IdleSettings(enabled=True, start_after_s=5))
    run(engine, clock, 20)
    engine.update(IdleSettings(enabled=False))
    run(engine, clock, 3)
    assert engine.status()["state"] == "off"
    assert np.allclose(backend.target_head_pose, np.eye(4), atol=1e-6)
    assert np.allclose(backend.target_antenna_joint_positions, np.zeros(2), atol=1e-6)


def test_settings_are_clamped():
    s = IdleSettings.from_dict(
        {
            "enabled": 1,
            "pace": "wild",
            "start_after_s": 1,
            "time_limit_min": 99999,
            "x": 1,
        }
    )
    assert (
        s.enabled is True
        and s.pace == "normal"
        and s.start_after_s == 5
        and s.time_limit_min == 1440
    )


def test_idle_move_choices_are_dances_and_non_feelings():
    emotions = ["dance1", "dance3", "relief1", "relief2", "waiting", "toc-toc-toc", "sad1", "yes1"]
    assert idle_mod.idle_move_choices(idle_mod.EMOTIONS_DATASET, emotions) == [
        "dance1", "dance3", "toc-toc-toc", "waiting"]
    dances = ["simple_nod", "chicken_peck"]
    assert idle_mod.idle_move_choices(idle_mod.DANCES_DATASET, dances) == ["chicken_peck", "simple_nod"]
    assert idle_mod.idle_move_choices("someone/else", ["a"]) == []


def test_moves_are_off_by_default_and_count_as_a_behaviour():
    assert IdleSettings().moves is False
    only_moves = IdleSettings(enabled=True, breathing=False, look_around=False, antennas=False, moves=True)
    assert only_moves.any_behaviour


def test_idle_moves_play_now_and_then_and_idling_carries_on(tmp_path, monkeypatch):
    monkeypatch.setenv(idle_mod.IDLE_FILE_ENV, str(tmp_path / "idle.json"))
    backend, clock = FakeBackend(), Clock()
    played = []

    def play(rng):
        played.append(clock.t)
        clock.t += 20  # the move takes 20 s and leaves the head elsewhere
        backend.target_head_pose = np.eye(4) @ np.diag([1, 1, 1, 1.0])
        backend.target_head_pose[0, 3] = 0.01
        return "chicken_peck"

    engine = IdleEngine(lambda: backend, lambda: True, rng=random.Random(2), clock=clock, play_move=play)
    engine.update(IdleSettings(enabled=True, start_after_s=5, moves=True, pace="lively"))
    run(engine, clock, 400)
    assert len(played) >= 2
    # Still idling (not handed over as if someone else had moved it), around the move's end pose.
    assert engine.status()["state"] == "moving"
    assert abs(backend.target_head_pose[0, 3] - 0.01) < 0.01


def test_no_idle_moves_unless_switched_on(setup):
    engine, backend, clock, _, _ = setup
    engine._play_move = lambda rng: (_ for _ in ()).throw(AssertionError("played"))
    engine.update(IdleSettings(enabled=True, start_after_s=5))
    run(engine, clock, 600)
    assert engine.status()["state"] == "moving"
