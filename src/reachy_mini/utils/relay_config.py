"""Remote access: which relay makes the robot reachable from outside its network.

Three choices:

* ``off`` (default in this fork): nothing goes to the internet. Local control
  (REST API, WebSockets, WebRTC on port 8443) works on the local network.
* ``huggingface``: Pollen's relay on Hugging Face, signed in with the robot's
  Hugging Face login, plus Hugging Face's TURN service (upstream behaviour).
* ``custom``: your own relay speaking the same protocol, e.g. the Cloudflare
  Worker that ships with Reachy Mini Local Studio. Signed in with a relay
  token; TURN credentials come from ``<url>/turn/credentials``, and the robot
  also opens a *command link* (``<url>/robot/link``) so its REST API can be
  reached through the relay.

Turning a relay on only enables that relay (and its TURN service): offline
mode still blocks telemetry, update checks and the Hugging Face app store.

Where the settings come from, later ones winning:

1. ``~/.config/reachy_mini/relay.json`` (``REACHY_MINI_RELAY_FILE`` to move
   it), written by Studio, e.g.::

       {"provider": "custom", "url": "https://reachy-relay.example.workers.dev",
        "token": "<relay key>.robot-1", "command_link": true}

2. Environment: ``REACHY_MINI_RELAY`` (provider), ``REACHY_CENTRAL_URL``,
   ``REACHY_RELAY_TOKEN``, ``REACHY_TURN_URL``, ``REACHY_MINI_RELAY_STUN``,
   ``REACHY_MINI_COMMAND_LINK`` (``0`` to turn it off).

With offline mode turned off (``REACHY_MINI_OFFLINE=0``) and nothing
configured, the provider is ``huggingface``, as upstream.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

RELAY_FILE_ENV = "REACHY_MINI_RELAY_FILE"
DEFAULT_RELAY_FILE = Path("~/.config/reachy_mini/relay.json")

OFF = "off"
HUGGINGFACE = "huggingface"
CUSTOM = "custom"
PROVIDERS = (OFF, HUGGINGFACE, CUSTOM)

HF_CENTRAL_URL = "https://pollen-robotics-reachy-mini-central.hf.space"
HF_TURN_URL = "https://fastrtc-turn-service.hf.space/credentials"
HF_STUN = "stun://stun.l.google.com:19302"
CUSTOM_STUN = "stun://stun.cloudflare.com:3478"
_FALSY = frozenset({"0", "false", "no", "off"})


@dataclass(frozen=True)
class RelaySettings:
    """The robot's remote access settings (see the module docstring)."""

    provider: str = OFF
    url: str = HF_CENTRAL_URL
    token: Optional[str] = None
    turn_url: Optional[str] = None
    stun: Optional[str] = None
    command_link: bool = False

    @property
    def enabled(self) -> bool:
        """Whether a relay is switched on."""
        return self.provider != OFF


def relay_file() -> Path:
    """Path of the relay settings file."""
    return Path(os.environ.get(RELAY_FILE_ENV) or DEFAULT_RELAY_FILE).expanduser()


def _read_file() -> dict[str, Any]:
    try:
        data = json.loads(relay_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logger.warning("Ignoring unreadable relay settings %s: %s", relay_file(), e)
        return {}
    return data if isinstance(data, dict) else {}


def relay_settings() -> RelaySettings:
    """Return the remote access settings (re-read on every call: cheap, and picks up edits)."""
    from reachy_mini.utils.offline import offline_mode

    data = _read_file()
    provider = str(os.environ.get("REACHY_MINI_RELAY") or data.get("provider") or "").strip().lower()
    if provider in ("hf", "hugging_face", "hugging-face"):
        provider = HUGGINGFACE
    if provider in ("cloudflare", "worker"):
        provider = CUSTOM
    if provider not in PROVIDERS:
        if provider:
            logger.warning("Unknown relay provider %r: remote access stays off", provider)
            provider = OFF
        else:
            provider = OFF if offline_mode() else HUGGINGFACE

    url = str(os.environ.get("REACHY_CENTRAL_URL") or data.get("url") or "").strip().rstrip("/")
    token = str(os.environ.get("REACHY_RELAY_TOKEN") or data.get("token") or "").strip() or None
    turn_url = str(os.environ.get("REACHY_TURN_URL") or data.get("turn_url") or "").strip() or None
    stun = str(os.environ.get("REACHY_MINI_RELAY_STUN") or data.get("stun") or "").strip() or None
    link_env = os.environ.get("REACHY_MINI_COMMAND_LINK")
    link = (link_env.strip().lower() not in _FALSY) if link_env is not None else bool(data.get("command_link", True))

    if provider == HUGGINGFACE:
        return RelaySettings(HUGGINGFACE, url or HF_CENTRAL_URL, None, turn_url or HF_TURN_URL,
                             stun or HF_STUN, False)
    if provider == CUSTOM:
        if not url:
            logger.warning("Custom relay selected without a url: remote access stays off")
            return RelaySettings()
        return RelaySettings(CUSTOM, url, token, turn_url or f"{url}/turn/credentials",
                             stun or CUSTOM_STUN, link)
    return RelaySettings()


def relay_token(force_refresh: bool = False) -> Optional[str]:
    """Return the bearer token for the relay and its TURN service (None: not signed in)."""
    settings = relay_settings()
    if settings.provider == HUGGINGFACE:
        from reachy_mini.apps.sources import hf_auth

        # Same call shape as upstream (only pass force_refresh when asked).
        return hf_auth.get_hf_token(True) if force_refresh else hf_auth.get_hf_token()
    if settings.provider == CUSTOM:
        return settings.token
    return None
