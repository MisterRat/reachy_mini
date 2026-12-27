"""Command link: the relay's requests replayed against the local API, token checked."""

import asyncio
import base64
import json

import aiohttp
import pytest
from aiohttp import web
from websockets.asyncio.server import serve

from reachy_mini.media import command_link as cl


@pytest.fixture
def local_api(unused_tcp_port_factory=None):
    """A tiny stand-in for the daemon's REST API."""
    seen: list = []

    async def handler(request: web.Request) -> web.Response:
        body = await request.read()
        seen.append({"method": request.method, "path": request.path_qs, "headers": dict(request.headers),
                     "body": body})
        if request.path == "/api/big":
            return web.Response(body=bytes(range(256)) * 3000, content_type="application/octet-stream")
        return web.json_response({"ok": True, "len": len(body)}, status=201 if request.method == "POST" else 200)

    return handler, seen


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_link_url():
    assert cl.link_url("https://r.example.dev/", "reachy mini") == "wss://r.example.dev/robot/link?name=reachy%20mini"
    assert cl.link_url("http://127.0.0.1:8787", "x") == "ws://127.0.0.1:8787/robot/link?name=x"


def test_handle_checks_the_access_token(monkeypatch, local_api):
    handler, seen = local_api

    async def go():
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        link = cl.CommandLink("http://unused", "relay", "bot", local_api=f"http://127.0.0.1:{port}")
        async with aiohttp.ClientSession() as http:
            monkeypatch.setattr(cl, "daemon_token", lambda: "robot-secret")
            refused = await link.handle({"method": "GET", "path": "/api/x", "headers": {}}, b"", http)
            wrong = await link.handle({"method": "GET", "path": "/api/x",
                                       "headers": {"X-Reachy-Token": "nope"}}, b"", http)
            ok = await link.handle({"method": "POST", "path": "/api/x?y=1",
                                    "headers": {"x-reachy-token": "robot-secret", "content-type": "text/plain"}},
                                   b"hello", http)
            bad = await link.handle({"method": "GET", "path": "http://evil/x",
                                     "headers": {"x-reachy-token": "robot-secret"}}, b"", http)
            monkeypatch.setattr(cl, "daemon_token", lambda: None)
            open_robot = await link.handle({"method": "GET", "path": "/api/x", "headers": {}}, b"", http)
        await runner.cleanup()
        return refused, wrong, ok, bad, open_robot

    refused, wrong, ok, bad, open_robot = run(go())
    assert refused[0] == 401 and wrong[0] == 401
    assert ok[0] == 201 and json.loads(ok[2]) == {"ok": True, "len": 5}
    assert bad[0] == 400
    assert open_robot[0] == 200
    forwarded = seen[0]
    assert forwarded["path"] == "/api/x?y=1"
    # The robot token is checked by the link and not passed on; neither is the relay key.
    assert "X-Reachy-Token" not in forwarded["headers"] and "Authorization" not in forwarded["headers"]


def test_full_link_against_a_fake_relay(monkeypatch, local_api):
    """Connect out to a relay, answer a chunked request, reconnect after a drop."""
    handler, seen = local_api
    monkeypatch.setattr(cl, "daemon_token", lambda: None)

    async def go():
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        api_port = site._server.sockets[0].getsockname()[1]

        connections: asyncio.Queue = asyncio.Queue()

        async def relay(ws):
            assert ws.request.headers["Authorization"] == "Bearer relay-key.robot"
            assert ws.request.path == "/robot/link?name=bot"
            await connections.put(ws)
            await ws.wait_closed()

        async with serve(relay, "127.0.0.1", 0, max_size=None) as server:
            port = server.sockets[0].getsockname()[1]
            link = cl.CommandLink(f"http://127.0.0.1:{port}", "relay-key.robot", "bot",
                                  local_api=f"http://127.0.0.1:{api_port}")
            link.start()
            ws = await asyncio.wait_for(connections.get(), 10)

            big = bytes(600 * 1024)
            parts = [big[i:i + cl.CHUNK] for i in range(0, len(big), cl.CHUNK)]
            for i, part in enumerate(parts):
                frame = {"t": "req" if i == 0 else "body", "id": 7, "body": base64.b64encode(part).decode(),
                         "more": i < len(parts) - 1}
                if i == 0:
                    frame.update(method="POST", path="/api/upload", headers={"content-type": "application/octet-stream"})
                await ws.send(json.dumps(frame))
            res = json.loads(await asyncio.wait_for(ws.recv(), 10))
            assert res["t"] == "res" and res["id"] == 7 and res["status"] == 201
            assert json.loads(base64.b64decode(res["body"])) == {"ok": True, "len": 600 * 1024}

            await ws.send(json.dumps({"t": "req", "id": 8, "method": "GET", "path": "/api/big", "headers": {}}))
            got, done = b"", False
            while not done:
                m = json.loads(await asyncio.wait_for(ws.recv(), 10))
                got += base64.b64decode(m["body"])
                done = not m["more"]
            assert got == bytes(range(256)) * 3000

            # Drop the link: it comes back by itself.
            await ws.close()
            ws2 = await asyncio.wait_for(connections.get(), 15)
            assert ws2 is not ws
            await asyncio.to_thread(link.stop)
        await runner.cleanup()

    run(go())
    assert [s["path"] for s in seen] == ["/api/upload", "/api/big"]


def test_a_silent_line_is_noticed(monkeypatch):
    """The network goes away without a word: the link gives up on it and connects again."""
    monkeypatch.setattr(cl, "PING_INTERVAL_S", 0.1)
    monkeypatch.setattr(cl, "SILENCE_S", 0.25)

    async def go():
        connections = []
        answering = [True]

        async def relay(ws):
            connections.append(ws)
            mine = len(connections)
            async for message in ws:
                if message == "ping" and (mine > 1 or answering[0]):
                    await ws.send("pong")

        async with serve(relay, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            link = cl.CommandLink(f"http://127.0.0.1:{port}", "relay", "bot")
            link.start()
            try:
                await asyncio.sleep(1.0)
                assert len(connections) == 1 and link.connected.is_set()  # answered: it stays
                answering[0] = False
                for _ in range(50):
                    await asyncio.sleep(0.1)
                    if len(connections) > 1 and link.connected.is_set():
                        break
                assert len(connections) == 2 and link.connected.is_set()
                await asyncio.sleep(0.6)
                assert len(connections) == 2
            finally:
                await asyncio.to_thread(link.stop)

    run(go())
