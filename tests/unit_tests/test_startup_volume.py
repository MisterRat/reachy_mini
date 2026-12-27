"""The robot starts at a set speaker volume (75% unless changed), saved on the robot."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from reachy_mini.daemon.app.routers import volume


def test_startup_volume_defaults_saves_and_is_applied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """75 by default, a saved value after that, and that value is what the speaker gets."""
    monkeypatch.setenv(volume.STARTUP_VOLUME_FILE_ENV, str(tmp_path / "volume.json"))
    assert volume.load_startup_volume() == 75
    volume.save_startup_volume(60)
    assert volume.load_startup_volume() == 60
    with pytest.raises(ValueError):
        volume.save_startup_volume(120)
    vc = MagicMock()
    monkeypatch.setattr(volume, "get_volume_control", lambda: vc)
    volume.apply_startup_volume()
    vc.set_output_volume.assert_called_once_with(60)


def test_a_broken_volume_never_stops_the_daemon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No sound card, or a broken file: the daemon starts anyway."""
    monkeypatch.setenv(volume.STARTUP_VOLUME_FILE_ENV, str(tmp_path / "volume.json"))
    (tmp_path / "volume.json").write_text("{nope")
    assert volume.load_startup_volume() == 75

    def boom() -> MagicMock:
        raise RuntimeError("no sound card")

    monkeypatch.setattr(volume, "get_volume_control", boom)
    volume.apply_startup_volume()
