"""Command link: reach the robot's REST API through your own relay.

The robot dials *out* to the relay (``<relay>/robot/link?name=<robot name>``,
a WebSocket signed in with the relay token) and keeps the connection open.
HTTP requests the relay receives for this robot arrive as frames; the link
replays them against the daemon's local API and sends the answers back.
Nothing on the robot's network accepts connections from the internet.

The robot's own **access token** still applies: a request through the link
must carry it (``X-Reachy-Token``) when the daemon has one, even though the
local replay comes from the robot itself. So even someone controlling the
relay can't drive the robot without that token.

Frames (JSON text; bodies base64, split in 256 KiB parts flagged ``more``)::

    relay -> robot  {"t": "req", "id", "method", "path", "headers", "body", "more"}
                    {"t": "body", "id", "body", "more"}
    robot -> relay  {"t": "res", "id", "status", "headers", "body", "more"}
                    {"t": "body", "id", "body", "more"}
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import random
import threading
from typing import Any, Callable, Optional

import aiohttp
import websockets

from reachy_mini.utils.access_token import daemon_token, token_matches
from reachy_mini.utils.proxy import proxy_for

logger = logging.getLogger(__name__)

CHUNK = 256 * 1024
PING_INTERVAL_S = 25.0
# No sign of life from the relay for this long: the line is dead, whatever the system still thinks.
SILENCE_S = 2.5 * PING_INTERVAL_S
REQUEST_TIMEOUT_S = 25.0
MAX_BACKOFF_S = 30.0
HOP_BY_HOP = frozenset({
    "connection", "keep-alive", "transfer-encoding", "upgrade", "host", "content-length",
    "x-reachy-token", "authorization", "proxy-authorization", "te", "trailer",
})


def local_api_url() -> str:
    """Return the daemon's REST API address as seen from the robot itself."""
    return os.environ.get("REACHY_MINI_API_URL", "http://127.0.0.1:8000").rstrip("/")


def link_url(relay_url: str, robot_name: str) -> str:
    """Return the relay's WebSocket address for this robot's command link."""
    from urllib.parse import quote

    base = relay_url.rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://"):]
    return f"{base}/robot/link?name={quote(robot_name, safe='')}"


class CommandLink:
    """Keeps the robot's outgoing command link to the relay open (own thread)."""

    def __init__(self, relay_url: str, token: str, robot_name: Callable[[], str] | str,
                 local_api: Optional[str] = None) -> None:
        """Set up the link; call start() to connect."""
        self.relay_url = relay_url
        self.token = token
        self._name = robot_name if callable(robot_name) else (lambda: robot_name)
        self.local_api = (local_api or local_api_url()).rstrip("/")
        self.connected = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._ws: Any = None

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        """Start the link thread (reconnects on its own)."""
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="command-link", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Close the link and stop the thread."""
        self._stop.set()
        loop, ws = self._loop, self._ws
        if loop and ws is not None:
            try:
                asyncio.run_coroutine_threadsafe(ws.close(), loop)
            except RuntimeError:
                pass
        if self._thread:
            self._thread.join(timeout=5)
        self.connected.clear()

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        try:
            loop.run_until_complete(self._main())
        finally:
            loop.close()
            self._loop = None

    async def _main(self) -> None:
        backoff = 1.0
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_S)) as http:
            while not self._stop.is_set():
                url = link_url(self.relay_url, self._name())
                try:
                    async with websockets.connect(
                        url,
                        additional_headers={"Authorization": f"Bearer {self.token}"},
                        ping_interval=None,
                        max_size=4 * 1024 * 1024,
                        open_timeout=15,
                    ) as ws:
                        self._ws = ws
                        self.connected.set()
                        backoff = 1.0
                        logger.info("[Command link] connected to the relay as %r", self._name())
                        await self._serve(ws, http)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 - keep retrying, log the reason
                    if not self._stop.is_set():
                        logger.warning("[Command link] %s", _describe(e))
                finally:
                    self._ws = None
                    self.connected.clear()
                if self._stop.is_set():
                    break
                await self._sleep(backoff * (1 + random.random() * 0.2))
                backoff = min(backoff * 2, MAX_BACKOFF_S)

    async def _sleep(self, seconds: float) -> None:
        end = asyncio.get_running_loop().time() + seconds
        while not self._stop.is_set() and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.2)

    # ------------------------------------------------------------------ serving

    async def _serve(self, ws: Any, http: aiohttp.ClientSession) -> None:
        partial: dict[int, tuple[dict[str, Any], list[bytes]]] = {}
        tasks: set[asyncio.Task[None]] = set()

        loop = asyncio.get_running_loop()
        heard = loop.time()

        async def pinger() -> None:
            while True:
                await asyncio.sleep(PING_INTERVAL_S)
                if loop.time() - heard > SILENCE_S:
                    # The network went away without a word (Wi-Fi, router): connect anew.
                    logger.warning("[Command link] the relay stopped answering; reconnecting")
                    ws.transport.abort()  # no goodbye: nobody would answer it
                    return
                await ws.send("ping")  # the relay answers "pong" without waking up

        ping_task = asyncio.create_task(pinger())
        try:
            async for raw in ws:
                heard = loop.time()
                if self._stop.is_set():
                    break
                if not isinstance(raw, str) or raw == "pong":
                    continue
                try:
                    m = json.loads(raw)
                except ValueError:
                    continue
                rid = m.get("id")
                if not isinstance(rid, int):
                    continue
                if m.get("t") == "req":
                    partial[rid] = (m, [])
                elif m.get("t") != "body" or rid not in partial:
                    continue
                if m.get("body"):
                    partial[rid][1].append(base64.b64decode(m["body"]))
                if m.get("more"):
                    continue
                head, parts = partial.pop(rid)
                task = asyncio.create_task(self._answer(ws, http, rid, head, b"".join(parts)))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        finally:
            ping_task.cancel()
            for t in tasks:
                t.cancel()

    async def _answer(self, ws: Any, http: aiohttp.ClientSession, rid: int, head: dict[str, Any], body: bytes) -> None:
        status, headers, out = await self.handle(head, body, http)
        parts = [out[i:i + CHUNK] for i in range(0, len(out), CHUNK)] or [b""]
        for i, part in enumerate(parts):
            frame: dict[str, Any] = {"t": "res" if i == 0 else "body", "id": rid,
                                     "body": base64.b64encode(part).decode("ascii"),
                                     "more": i < len(parts) - 1}
            if i == 0:
                frame.update(status=status, headers=headers)
            await ws.send(json.dumps(frame))

    async def handle(self, head: dict[str, Any], body: bytes,
                     http: aiohttp.ClientSession) -> tuple[int, dict[str, str], bytes]:
        """Replay one relayed request against the local API (access token checked first)."""
        headers = {str(k).lower(): str(v) for k, v in (head.get("headers") or {}).items()}
        expected = daemon_token()
        if expected and not token_matches(headers.get("x-reachy-token"), expected):
            return 401, {"content-type": "application/json"}, b'{"detail":"Invalid or missing access token"}'

        method = str(head.get("method") or "GET").upper()
        path = str(head.get("path") or "/")
        if not path.startswith("/") or path.startswith("//") or "://" in path.split("?")[0]:
            return 400, {"content-type": "application/json"}, b'{"detail":"Bad path"}'
        forward = {k: v for k, v in headers.items() if k not in HOP_BY_HOP}
        try:
            url = self.local_api + path
            async with http.request(method, url, headers=forward, data=body or None,
                                    allow_redirects=False, proxy=proxy_for(url)) as r:
                out = await r.read()
                resp_headers = {k.lower(): v for k, v in r.headers.items()
                                if k.lower() not in HOP_BY_HOP and k.lower() != "content-encoding"}
                return r.status, resp_headers, out
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            return 502, {"content-type": "application/json"}, json.dumps(
                {"detail": f"Robot API unavailable: {_describe(e)}"}).encode()


def _describe(e: BaseException) -> str:
    status = getattr(getattr(e, "response", None), "status_code", None)
    if status in (401, 403):
        return "the relay refused the relay token (check it in Studio)"
    return f"{type(e).__name__}: {e}" if str(e) else type(e).__name__


_link: Optional[CommandLink] = None


def start_command_link(relay_url: str, token: str, robot_name: Callable[[], str] | str) -> CommandLink:
    """Start (or restart) the robot's command link."""
    global _link
    if _link is not None:
        _link.stop()
    _link = CommandLink(relay_url, token, robot_name)
    _link.start()
    return _link


def stop_command_link() -> None:
    """Stop the robot's command link, if any."""
    global _link
    if _link is not None:
        _link.stop()
        _link = None
