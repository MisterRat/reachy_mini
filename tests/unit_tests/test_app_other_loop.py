"""An app started from one event loop can be stopped from another.

The daemon has several: the web API's, the data-channel relay's and the
startup-app runner's. An app started from one and stopped from another used to
fail with "attached to a different loop" (and the robot answered HTTP 400).
"""

import asyncio
import sys
import threading
from pathlib import Path

import pytest

from reachy_mini.apps import manager as manager_module
from reachy_mini.apps.manager import AppManager
from reachy_mini.apps.sources import local_common_venv

APP = "import time\ntry:\n    time.sleep(30)\nexcept KeyboardInterrupt:\n    pass\n"


def test_stop_from_another_loop(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Started on one loop, stopped from another: it stops."""
    (tmp_path / "fake_app.py").write_text(APP)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(local_common_venv, "get_app_module", lambda *a: "fake_app")
    monkeypatch.setattr(local_common_venv, "get_app_python", lambda *a: sys.executable)
    monkeypatch.setattr(manager_module.telemetry, "capture", lambda *a, **k: None)

    mngr = AppManager()
    other = asyncio.new_event_loop()  # like the data-channel relay's loop
    t = threading.Thread(target=other.run_forever, daemon=True)
    t.start()
    try:
        asyncio.run_coroutine_threadsafe(mngr.start_app("fake_app"), other).result(timeout=30)
        assert mngr.is_app_running()
        asyncio.run(mngr.stop_current_app(timeout=10))  # from another loop, like the web API
        assert not mngr.is_app_running()
    finally:
        other.call_soon_threadsafe(other.stop)
        t.join(timeout=5)
