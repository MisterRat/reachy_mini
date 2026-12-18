"""Remote access choice: off / Hugging Face / your own relay."""

import json

import pytest

from reachy_mini.utils import relay_config as rc


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for k in ("REACHY_MINI_RELAY", "REACHY_CENTRAL_URL", "REACHY_RELAY_TOKEN", "REACHY_TURN_URL",
              "REACHY_MINI_RELAY_STUN", "REACHY_MINI_COMMAND_LINK"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv(rc.RELAY_FILE_ENV, str(tmp_path / "relay.json"))
    return tmp_path / "relay.json"


def test_offline_default_is_off(monkeypatch):
    monkeypatch.setenv("REACHY_MINI_OFFLINE", "1")
    s = rc.relay_settings()
    assert s.provider == rc.OFF and not s.enabled
    assert rc.relay_token() is None


def test_online_default_is_hugging_face_as_upstream(monkeypatch):
    monkeypatch.setenv("REACHY_MINI_OFFLINE", "0")
    s = rc.relay_settings()
    assert s.provider == rc.HUGGINGFACE
    assert s.url == rc.HF_CENTRAL_URL and s.turn_url == rc.HF_TURN_URL
    assert not s.command_link


def test_hugging_face_chosen_in_offline_mode(monkeypatch, clean_env):
    monkeypatch.setenv("REACHY_MINI_OFFLINE", "1")
    clean_env.write_text(json.dumps({"provider": "huggingface"}))
    s = rc.relay_settings()
    assert s.enabled and s.provider == rc.HUGGINGFACE and s.stun == rc.HF_STUN
    monkeypatch.setattr("reachy_mini.apps.sources.hf_auth.get_hf_token", lambda force=False: "hf_abc")
    assert rc.relay_token() == "hf_abc"


def test_custom_relay_from_file(monkeypatch, clean_env):
    monkeypatch.setenv("REACHY_MINI_OFFLINE", "1")
    clean_env.write_text(json.dumps({"provider": "cloudflare", "url": "https://relay.example.workers.dev/",
                                     "token": "key.robot-1"}))
    s = rc.relay_settings()
    assert s.provider == rc.CUSTOM
    assert s.url == "https://relay.example.workers.dev"
    assert s.turn_url == "https://relay.example.workers.dev/turn/credentials"
    assert s.stun == rc.CUSTOM_STUN and s.command_link
    assert rc.relay_token() == "key.robot-1"


def test_env_overrides_file(monkeypatch, clean_env):
    clean_env.write_text(json.dumps({"provider": "custom", "url": "https://a.example", "token": "t"}))
    monkeypatch.setenv("REACHY_MINI_RELAY", "off")
    assert rc.relay_settings().provider == rc.OFF
    monkeypatch.setenv("REACHY_MINI_RELAY", "custom")
    monkeypatch.setenv("REACHY_MINI_COMMAND_LINK", "0")
    monkeypatch.setenv("REACHY_RELAY_TOKEN", "env-token")
    s = rc.relay_settings()
    assert s.token == "env-token" and not s.command_link


def test_custom_without_url_stays_off(clean_env):
    clean_env.write_text(json.dumps({"provider": "custom", "token": "t"}))
    assert rc.relay_settings().provider == rc.OFF


def test_unknown_or_broken_settings_stay_off(monkeypatch, clean_env):
    monkeypatch.setenv("REACHY_MINI_OFFLINE", "1")
    clean_env.write_text("{not json")
    assert rc.relay_settings().provider == rc.OFF
    clean_env.write_text(json.dumps({"provider": "somewhere"}))
    assert rc.relay_settings().provider == rc.OFF
