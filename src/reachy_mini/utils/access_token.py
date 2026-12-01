"""Access token: network clients must present it to use the robot.

When a token is configured on the robot, the daemon refuses any connection
from another machine (REST API, WebSockets and WebRTC signalling) that does
not carry it. Connections from the robot itself (``localhost``: the apps
running on the robot, the daemon's own services) never need it.

Where the daemon finds its token, in order:

1. ``REACHY_MINI_ACCESS_TOKEN`` environment variable,
2. the file named by ``REACHY_MINI_ACCESS_TOKEN_FILE``, or by default
   ``~/.config/reachy_mini/access_token``.

No token anywhere means no authentication (upstream behaviour).

How clients send it (any one of):

* ``Authorization: Bearer <token>`` header,
* ``X-Reachy-Token: <token>`` header,
* ``?token=<token>`` query parameter (for browsers opening WebSockets, which
  cannot set headers).

The Python SDK takes ``ReachyMini(token=...)`` or the same
``REACHY_MINI_ACCESS_TOKEN`` environment variable; the JavaScript SDK takes
``new ReachyMini({ signalingUrl, token })``.
"""

from __future__ import annotations

import hmac
import ipaddress
import os
import secrets
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

TOKEN_ENV = "REACHY_MINI_ACCESS_TOKEN"
TOKEN_FILE_ENV = "REACHY_MINI_ACCESS_TOKEN_FILE"
DEFAULT_TOKEN_FILE = Path("~/.config/reachy_mini/access_token")
HEADER = "X-Reachy-Token"
QUERY_PARAM = "token"
# 32 random bytes, URL-safe base64: 43 characters, 256 bits.
TOKEN_BYTES = 32


def generate_token() -> str:
    """Return a new random access token."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def token_file() -> Path:
    """Path of the daemon's token file."""
    return Path(os.environ.get(TOKEN_FILE_ENV) or DEFAULT_TOKEN_FILE).expanduser()


def daemon_token() -> str | None:
    """Return the token the daemon requires from network clients, or None (no auth)."""
    token = os.environ.get(TOKEN_ENV, "").strip()
    if token:
        return token
    try:
        token = token_file().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return token or None


def is_loopback(host: str | None) -> bool:
    """Return True for connections from the machine itself."""
    if not host:
        return False
    host = host.strip().strip("[]").lower()
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_loopback


def token_matches(presented: str | None, expected: str) -> bool:
    """Constant-time comparison."""
    if not presented:
        return False
    return hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))


def token_from_request(headers: dict[str, str], query_string: str) -> str | None:
    """Extract a presented token from lower-cased *headers* or the query string."""
    auth = headers.get("authorization", "")
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    if headers.get(HEADER.lower()):
        return headers[HEADER.lower()].strip()
    values = parse_qs(query_string).get(QUERY_PARAM)
    return values[0].strip() if values else None


# ---------------------------------------------------------------- client side

_client_token: str | None = None


def set_client_token(token: str | None) -> None:
    """Set the token this process sends to the daemon (overrides the env var)."""
    global _client_token
    _client_token = token.strip() if token else None


def client_token() -> str | None:
    """Return the token this process sends: set_client_token() or the env var."""
    return _client_token or os.environ.get(TOKEN_ENV, "").strip() or None


def auth_headers() -> dict[str, str]:
    """Headers carrying the client token (empty when there is none)."""
    token = client_token()
    return {"Authorization": f"Bearer {token}"} if token else {}


def with_token(url: str) -> str:
    """*url* with ``?token=`` added (for WebSocket/signalling URIs)."""
    token = client_token()
    if not token:
        return url
    parts = urlsplit(url)
    query = f"{parts.query}&" if parts.query else ""
    path = parts.path or "/"
    return urlunsplit(
        (parts.scheme, parts.netloc, path, query + urlencode({QUERY_PARAM: token}), "")
    )
