"""Access token: daemon config, request checks, HTTP/WS middleware, signalling guard."""

import asyncio
import json
import socket

import pytest
import websockets
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient

from reachy_mini.daemon.app.middleware import AccessTokenMiddleware
from reachy_mini.media.signaling_guard import SignalingGuard
from reachy_mini.utils import access_token as at


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
    """Isolate every test from real token config."""
    monkeypatch.delenv(at.TOKEN_ENV, raising=False)
    monkeypatch.setenv(at.TOKEN_FILE_ENV, str(tmp_path / "access_token"))
    at.set_client_token(None)


def test_generated_tokens_are_long_and_unique() -> None:
    """Tokens carry 256 bits and never repeat."""
    tokens = {at.generate_token() for _ in range(50)}
    assert len(tokens) == 50
    assert all(len(t) >= 43 for t in tokens)


def test_daemon_token_sources(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
    """No token by default; the file is read; the env var wins."""
    assert at.daemon_token() is None
    (tmp_path / "access_token").write_text("from-file\n")
    assert at.daemon_token() == "from-file"
    monkeypatch.setenv(at.TOKEN_ENV, "from-env")
    assert at.daemon_token() == "from-env"


def test_token_from_request_and_loopback() -> None:
    """Bearer, X-Reachy-Token and ?token= are all accepted."""
    assert at.token_from_request({"authorization": "Bearer a"}, "") == "a"
    assert at.token_from_request({"x-reachy-token": "b"}, "") == "b"
    assert at.token_from_request({}, "x=1&token=c") == "c"
    assert at.token_from_request({}, "") is None
    assert at.is_loopback("127.0.0.1") and at.is_loopback("::1")
    assert at.is_loopback("::ffff:127.0.0.1") and at.is_loopback("localhost")
    assert not at.is_loopback("192.168.1.10") and not at.is_loopback(None)
    assert at.token_matches("x", "x") and not at.token_matches("y", "x")
    assert not at.token_matches(None, "x")


def test_client_side_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The SDK sends the explicit token, else the env var."""
    assert at.auth_headers() == {} and at.with_token("ws://h:8443") == "ws://h:8443"
    monkeypatch.setenv(at.TOKEN_ENV, "env-tok")
    assert at.auth_headers() == {"Authorization": "Bearer env-tok"}
    at.set_client_token("mine")
    assert at.with_token("ws://h:8443") == "ws://h:8443/?token=mine"


def _app() -> FastAPI:
    app = FastAPI()

    @app.get("/api/x")
    def x() -> dict[str, bool]:
        return {"ok": True}

    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("hi")
        await websocket.close()

    app.add_middleware(AccessTokenMiddleware, token="s3cret")
    return app


def test_middleware_rejects_network_clients_without_token() -> None:
    """A client on the network needs the token, for HTTP and WebSockets."""
    client = TestClient(_app(), client=("192.168.1.20", 5000))
    r = client.get("/api/x")
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Bearer")
    assert (
        client.get("/api/x", headers={"Authorization": "Bearer nope"}).status_code
        == 401
    )
    assert client.get("/api/x", headers={"Authorization": "Bearer s3cret"}).json() == {
        "ok": True
    }
    assert client.get("/api/x", headers={"X-Reachy-Token": "s3cret"}).status_code == 200
    assert client.get("/api/x?token=s3cret").status_code == 200
    assert client.options("/api/x").status_code != 401  # CORS preflight
    with pytest.raises(Exception):
        with client.websocket_connect("/ws"):
            pass
    with client.websocket_connect("/ws?token=s3cret") as ws:
        assert ws.receive_text() == "hi"


def test_middleware_lets_the_robot_itself_through() -> None:
    """Apps on the robot (loopback) need no token."""
    client = TestClient(_app(), client=("127.0.0.1", 5000))
    assert client.get("/api/x").status_code == 200


def _lan_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            ip = s.getsockname()[0]
    except OSError:
        return None
    return None if at.is_loopback(ip) else ip


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_signaling_guard() -> None:
    """The guard relays authorised clients and refuses the rest."""
    lan = _lan_ip()
    if lan is None:
        pytest.skip("no non-loopback address to test from")
    internal, public = _free_port(), _free_port()

    async def run() -> None:
        async def upstream(ws) -> None:  # type: ignore[no-untyped-def]
            await ws.send(json.dumps({"type": "welcome", "peerId": "p"}))
            async for msg in ws:
                await ws.send(msg)

        async with websockets.serve(upstream, "127.0.0.1", internal):
            guard = SignalingGuard("s3cret", "0.0.0.0", public, internal)
            guard.start()
            try:
                for url in (f"ws://{lan}:{public}", f"ws://{lan}:{public}/?token=bad"):
                    with pytest.raises(websockets.InvalidStatus) as e:
                        async with websockets.connect(url, proxy=None):
                            pass
                    assert e.value.response.status_code == 401
                for url in (
                    f"ws://{lan}:{public}/?token=s3cret",
                    f"ws://127.0.0.1:{public}",
                ):
                    async with websockets.connect(url, proxy=None) as ws:
                        assert json.loads(await ws.recv())["type"] == "welcome"
                        await ws.send("ping")
                        assert await ws.recv() == "ping"
            finally:
                guard.stop()

    asyncio.run(run())
