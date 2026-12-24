"""How closely the head follows faces: saved on the robot, changed live, lighter by default."""

from __future__ import annotations

from pathlib import Path

import pytest

from reachy_mini.vision import face_tracking as ft


def test_rate_is_saved_and_defaults_to_balanced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The choice survives a restart; a broken file falls back to the default."""
    monkeypatch.setenv(ft.TRACKING_FILE_ENV, str(tmp_path / "tracking.json"))
    assert ft.load_tracking_rate() == "balanced"
    ft.save_tracking_rate("light")
    assert ft.load_tracking_rate() == "light"
    with pytest.raises(ValueError):
        ft.save_tracking_rate("ludicrous")
    (tmp_path / "tracking.json").write_text("not json")
    assert ft.load_tracking_rate() == "balanced"


def test_tracker_pace_changes_its_detection_rate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Changing the pace changes how often the detector runs."""
    monkeypatch.setenv(ft.TRACKING_FILE_ENV, str(tmp_path / "tracking.json"))
    tracker = ft.FaceTracker()
    assert tracker.fps == 5.0
    tracker.set_rate("smooth")
    assert tracker.fps == 10.0
    with pytest.raises(ValueError):
        tracker.set_rate("fast")
