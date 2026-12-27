"""Whether the head moves along with what the robot says and plays: saved on the robot, off until chosen.

Apps that move the head themselves while they talk (the conversation app) follow it too.
"""

import json
import os
from pathlib import Path

WOBBLING_FILE_ENV = "REACHY_MINI_WOBBLING_FILE"
DEFAULT_WOBBLING_FILE = "~/.config/reachy_mini/wobbling.json"


def _file() -> Path:
    return Path(os.environ.get(WOBBLING_FILE_ENV) or DEFAULT_WOBBLING_FILE).expanduser()


def load_wobbling() -> bool:
    """Return the saved choice; off when there is none."""
    try:
        return json.loads(_file().read_text(encoding="utf-8"))["enabled"] is True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def save_wobbling(enabled: bool) -> None:
    """Save the choice."""
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"enabled": enabled}) + "\n", encoding="utf-8")
