"""Repo-wide test setup."""

import pytest


@pytest.fixture(autouse=True)
def _no_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep daemon-booting tests from sending events or touching the user config."""
    monkeypatch.setenv("REACHY_MINI_TELEMETRY", "0")
    # The fork defaults to offline mode; the upstream suite tests the online
    # code paths (with the network mocked). test_offline_mode.py clears this.
    monkeypatch.setenv("REACHY_MINI_OFFLINE", "0")
