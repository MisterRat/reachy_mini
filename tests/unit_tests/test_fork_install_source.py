"""A daemon installed from a fork keeps installing from that fork."""

import json
import shlex

from reachy_mini.utils.wireless_version import update_available, utils

FORK = "https://github.com/MisterRat/reachy_mini.git"


class _Dist:
    def __init__(self, text: str) -> None:
        self._text = text

    def read_text(self, name: str) -> str:
        return self._text


def test_install_source_records_repo_url(monkeypatch) -> None:
    """get_install_source reports which repository a git install came from."""
    text = json.dumps(
        {"url": FORK, "vcs_info": {"vcs": "git", "requested_revision": "main"}}
    )
    monkeypatch.setattr(update_available, "distribution", lambda name: _Dist(text))
    monkeypatch.setattr(update_available, "version", lambda name: "1.0.0")
    result = update_available.get_install_source("reachy_mini")
    assert result["source"] == "git"
    assert result["git_url"] == FORK


def test_git_url_overrides_upstream_repo(monkeypatch) -> None:
    """build_install_command installs the ref from the given repository."""
    monkeypatch.setattr(utils, "_check_uv_available", lambda: True)
    cmd, _ = utils.build_install_command("", git_ref="main", git_url=FORK)
    step1 = shlex.split(cmd.split(" && ", 1)[0])
    assert f"reachy-mini[] @ git+{FORK}@main" in step1
    assert not any("pollen-robotics" in tok for tok in step1)


def test_upstream_is_still_the_default(monkeypatch) -> None:
    """Without git_url the upstream repository is used, as before."""
    monkeypatch.setattr(utils, "_check_uv_available", lambda: True)
    cmd, _ = utils.build_install_command("", git_ref="main")
    assert "git+https://github.com/pollen-robotics/reachy_mini.git@main" in cmd
