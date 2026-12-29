"""The versions the robot reports to Studio over a relay."""

import json
from types import SimpleNamespace

import pytest

from reachy_mini.utils import installed_versions as iv


@pytest.mark.parametrize("origin,said", [
    (None, "pollen 1.16.0"),
    ({"url": "https://example.com/fork/reachy_mini", "vcs_info": {"requested_revision": "v1.16.0-local.3"}}, "v1.16.0-local.3"),
    ({"url": "https://github.com/pollen-robotics/reachy_mini", "vcs_info": {"requested_revision": "main"}}, ""),
    ({"url": "file:///src", "dir_info": {"editable": True}}, ""),
])
def test_software_ref(monkeypatch, origin, said):
    text = json.dumps(origin) if origin else None
    monkeypatch.setattr(iv, "distribution", lambda _n: SimpleNamespace(version="1.16.0", read_text=lambda _f: text))
    assert iv.software_ref() == said


def test_conversation_release(tmp_path):
    venv, home = tmp_path / "venv", tmp_path / "home"
    assert iv.conversation_release(venv, home) == ""  # no apps environment: can't tell
    site = venv / "lib/python3.12/site-packages"
    site.mkdir(parents=True)
    assert iv.conversation_release(venv, home) == "none"
    (site / "reachy_mini_conversation_app-1.3.1.dist-info").mkdir()
    (site / "reachy_mini_conversation_app").mkdir()
    assert iv.conversation_release(venv, home) == "pollen"
    (site / "reachy_mini_conversation_app/local_first.py").touch()
    assert iv.conversation_release(venv, home) == ""
    marker = home / iv.STUDIO_MARKER
    marker.parent.mkdir(parents=True)
    marker.write_text("v1.3.1-local.9\n")
    assert iv.conversation_release(venv, home) == "v1.3.1-local.9"
