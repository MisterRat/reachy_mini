"""Offline mode: the daemon never contacts the internet on its own.

Default ON in this fork. With offline mode the daemon:

* sends no telemetry (PostHog),
* starts no remote access relay and fetches no TURN credentials, and uses no
  public STUN server for WebRTC, unless remote access is turned on (Hugging
  Face's relay or your own, see :mod:`reachy_mini.utils.relay_config`);
  turning it on enables only that relay and its TURN service,
* does not download or refresh recorded-move datasets in the background,
* does not query the Hugging Face app store or check for app / daemon updates.

Local control is unaffected: the REST API, the WebSocket endpoints and the
WebRTC signalling server on port 8443 all work on the local network.

Set ``REACHY_MINI_OFFLINE=0`` (or ``false`` / ``no`` / ``off``) to restore the
upstream online behaviour.
"""

import os

OFFLINE_ENV = "REACHY_MINI_OFFLINE"
_FALSY = frozenset({"0", "false", "no", "off"})


def offline_mode() -> bool:
    """Return True unless ``REACHY_MINI_OFFLINE`` is set to a falsy value."""
    return os.environ.get(OFFLINE_ENV, "").strip().lower() not in _FALSY


def apply_offline_env() -> None:
    """Make third-party libraries stay offline too (call once at startup).

    ``huggingface_hub`` then serves recorded-move datasets from the local
    cache only (the robot ships with the emotions library pre-downloaded)
    and sends no telemetry of its own.
    """
    if not offline_mode():
        return
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("DO_NOT_TRACK", "1")


OFFLINE_MESSAGE = (
    "Disabled in offline mode (set REACHY_MINI_OFFLINE=0 to allow internet access)"
)
