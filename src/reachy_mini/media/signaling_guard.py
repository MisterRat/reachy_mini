"""Token gate in front of the WebRTC signalling server.

GStreamer's built-in signalling server (``webrtcsink`` with
``run-signalling-server``) has no authentication. When an access token is
set, the media server moves it to ``127.0.0.1:INTERNAL_PORT`` and this guard
listens on the public port (8443) instead: it checks the token (loopback
clients are exempt), then relays the WebSocket to the internal server.

Clients pass the token as ``?token=`` (browsers cannot set WebSocket
headers), ``Authorization: Bearer`` or ``X-Reachy-Token``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from http import HTTPStatus

import websockets
from websockets.asyncio.server import ServerConnection, serve
from websockets.http11 import Request, Response

from reachy_mini.utils.access_token import (
    is_loopback,
    token_from_request,
    token_matches,
)

PUBLIC_PORT = 8443
INTERNAL_PORT = int(os.environ.get("REACHY_MINI_SIGNALING_INTERNAL_PORT", "8444"))

logger = logging.getLogger(__name__)


class SignalingGuard:
    """Run the token-checking WebSocket relay in its own thread."""

    def __init__(
        self,
        token: str,
        public_host: str = "0.0.0.0",
        public_port: int = PUBLIC_PORT,
        internal_port: int = INTERNAL_PORT,
    ) -> None:
        """Prepare the guard; call start() to listen."""
        self._token = token
        self._public = (public_host, public_port)
        self._internal_url = f"ws://127.0.0.1:{internal_port}"
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stop: asyncio.Event | None = None
        self._ready = threading.Event()
        self._error: BaseException | None = None

    # ---------------------------------------------------------------- lifecycle

    def start(self, timeout: float = 5.0) -> None:
        """Start listening; raises if the public port cannot be opened."""
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run, name="signaling-guard", daemon=True
        )
        self._thread.start()
        self._ready.wait(timeout)
        if self._error is not None:
            raise RuntimeError(
                f"signalling guard could not listen on {self._public}: {self._error}"
            )
        logger.info(
            "Signalling on %s:%d requires the access token (relaying to %s)",
            *self._public,
            self._internal_url,
        )

    def stop(self) -> None:
        """Stop listening and close open relays."""
        if self._loop is not None and self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._thread = None

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        try:
            self._loop.run_until_complete(self._serve())
        except BaseException as e:  # noqa: BLE001 - reported to start()
            self._error = e
            self._ready.set()
        finally:
            self._loop.close()

    async def _serve(self) -> None:
        self._stop = asyncio.Event()
        async with serve(
            self._relay,
            *self._public,
            process_request=self._check,
            max_size=None,
            ping_interval=None,
        ):
            self._ready.set()
            await self._stop.wait()

    # ---------------------------------------------------------------- per client

    def _check(self, connection: ServerConnection, request: Request) -> Response | None:
        remote = connection.remote_address[0] if connection.remote_address else None
        if is_loopback(remote):
            return None
        headers = {k.lower(): v for k, v in request.headers.raw_items()}
        query = request.path.partition("?")[2]
        if token_matches(token_from_request(headers, query), self._token):
            return None
        logger.info("Rejected signalling connection from %s: bad access token", remote)
        return connection.respond(HTTPStatus.UNAUTHORIZED, "access token required\n")

    async def _relay(self, client: ServerConnection) -> None:
        try:
            async with websockets.connect(
                self._internal_url, max_size=None, ping_interval=None
            ) as upstream:

                async def pump(src, dst) -> None:  # type: ignore[no-untyped-def]
                    async for message in src:
                        await dst.send(message)

                tasks = [
                    asyncio.create_task(pump(client, upstream)),
                    asyncio.create_task(pump(upstream, client)),
                ]
                _done, pending = await asyncio.wait(
                    tasks, return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
        except (OSError, websockets.WebSocketException) as e:
            logger.debug("signalling relay closed: %s", e)
