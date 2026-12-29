"""Which robot software and conversation app are installed.

For Studio when it reaches the robot through a relay: without SSH it can't look by itself.
"""

import json
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

APPS_VENV = Path("/venvs/apps_venv")
CONVERSATION_APP = "reachy_mini_conversation_app"
# Studio notes here which release of the conversation app it installed.
STUDIO_MARKER = Path(".config/reachy_mini/conversation_app/.studio-release")


def software_ref() -> str:
    """Return the release the robot software was installed from, "pollen <version>" or ""."""
    try:
        dist = distribution("reachy_mini")
        origin = json.loads(dist.read_text("direct_url.json") or "{}")
    except (PackageNotFoundError, ValueError):
        return ""
    if not origin:
        return f"pollen {dist.version}"
    if "pollen-robotics" in str(origin.get("url")):
        return ""
    return str(origin.get("vcs_info", {}).get("requested_revision") or "")


def conversation_release(venv: Path = APPS_VENV, home: Path | None = None) -> str:
    """Return the conversation app's release, "pollen", "none" (not installed) or "" (can't tell)."""
    site = next(iter(venv.glob("lib/python3*/site-packages")), None)
    if site is None:
        return ""
    if next(iter(site.glob(f"{CONVERSATION_APP}-*.dist-info")), None) is None:
        return "none"
    if not (site / CONVERSATION_APP / "local_first.py").exists():
        return "pollen"
    try:
        marker = ((home or Path.home()) / STUDIO_MARKER).read_text(encoding="utf-8")
    except OSError:
        return ""
    return marker.strip().splitlines()[-1] if marker.strip() else ""
