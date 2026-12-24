"""Offline mode (fork default): no telemetry, relay, TURN, STUN or HF lookups."""

import asyncio

import pytest

from reachy_mini.apps.sources import app_update_checker, hf_space
from reachy_mini.daemon import telemetry
from reachy_mini.utils import offline


@pytest.fixture
def online(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the test with offline mode turned off."""
    monkeypatch.setenv(offline.OFFLINE_ENV, "0")


@pytest.mark.parametrize("value", ["", "1", "true", "yes", "anything"])
def test_offline_is_default(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    """Offline mode is on unless explicitly disabled."""
    monkeypatch.setenv(offline.OFFLINE_ENV, value)
    assert offline.offline_mode() is True


@pytest.mark.parametrize("value", ["0", "false", "No", "OFF"])
def test_offline_can_be_turned_off(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    """Falsy values restore the upstream online behaviour."""
    monkeypatch.setenv(offline.OFFLINE_ENV, value)
    assert offline.offline_mode() is False


def test_telemetry_blocked_and_default_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Telemetry never runs offline, and reports itself as off."""
    for var in ("REACHY_MINI_TELEMETRY", "DO_NOT_TRACK", "HF_HUB_DISABLE_TELEMETRY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv(offline.OFFLINE_ENV, raising=False)
    assert telemetry.disabled_by_env() is True
    assert telemetry.user_enabled() is False


def test_telemetry_env_still_respected_online(
    monkeypatch: pytest.MonkeyPatch, online: None
) -> None:
    """With offline mode off, the upstream env switches still apply."""
    for var in ("REACHY_MINI_TELEMETRY", "DO_NOT_TRACK", "HF_HUB_DISABLE_TELEMETRY"):
        monkeypatch.delenv(var, raising=False)
    assert telemetry.disabled_by_env() is False
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    assert telemetry.disabled_by_env() is True


def test_apply_offline_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Third-party libraries are told to stay offline too."""
    monkeypatch.delenv(offline.OFFLINE_ENV, raising=False)
    for var in ("HF_HUB_OFFLINE", "HF_HUB_DISABLE_TELEMETRY", "DO_NOT_TRACK"):
        monkeypatch.delenv(var, raising=False)
    offline.apply_offline_env()
    import os

    assert os.environ["HF_HUB_OFFLINE"] == "1"
    assert os.environ["HF_HUB_DISABLE_TELEMETRY"] == "1"


def test_hf_app_store_returns_nothing_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """App store and update lookups never open a connection."""
    monkeypatch.delenv(offline.OFFLINE_ENV, raising=False)

    class NoNetwork:
        def __init__(self, *a: object, **k: object) -> None:
            raise AssertionError("network used in offline mode")

    monkeypatch.setattr(hf_space.aiohttp, "ClientSession", NoNetwork)
    monkeypatch.setattr(app_update_checker.aiohttp, "ClientSession", NoNetwork)
    assert asyncio.run(hf_space.list_available_apps()) == []
    assert asyncio.run(hf_space.list_all_apps()) == []
    assert asyncio.run(app_update_checker.get_space_latest_sha("a/b")) is None
