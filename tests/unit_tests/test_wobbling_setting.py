"""Whether the head moves along with speech and sounds: saved on the robot, off until chosen."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from reachy_mini.motion import wobbling_setting as ws


@pytest.fixture(autouse=True)
def _own_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "wobbling.json"
    monkeypatch.setenv(ws.WOBBLING_FILE_ENV, str(path))
    return path


def test_off_until_chosen_and_kept(_own_file: Path) -> None:
    """Off by default, the choice survives a restart, and a broken file means off."""
    assert ws.load_wobbling() is False
    ws.save_wobbling(True)
    assert ws.load_wobbling() is True
    for broken in ("not json", "[]", '{"enabled": "yes"}'):
        _own_file.write_text(broken)
        assert ws.load_wobbling() is False


def test_the_choice_works_at_once_and_after_a_scripted_move(sim_backend: Any) -> None:
    """Switching it acts at once; what a scripted move switched off comes back only if it was chosen."""
    media = sim_backend._media_server
    sim_backend.apply_saved_wobbling()
    media.enable_wobbling.assert_not_called()

    sim_backend.set_wobbling(True)
    media.enable_wobbling.assert_called_once()
    sim_backend._quiesce_aim_sources()
    sim_backend.apply_saved_wobbling()
    assert media.enable_wobbling.call_count == 2

    media.disable_wobbling.reset_mock()
    sim_backend.set_wobbling(False)
    media.disable_wobbling.assert_called_once()
    assert ws.load_wobbling() is False
