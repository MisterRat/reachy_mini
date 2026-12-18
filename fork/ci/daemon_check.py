#!/usr/bin/env python3
"""Fork check: run the simulated robot and prove the fork's promises still hold.

Starts the daemon in mockup-simulation mode (no robot, no MuJoCo) with an
access token, the way the fork installs it, and checks:

* access token: the robot itself (loopback) gets in without it; another
  machine is refused without it, and let in with it (both header forms);
  the WebRTC signalling port refuses other machines without it,
* moves: a goto reaches its target,
* idle behaviours: off by default, start moving the robot after a few idle
  seconds when switched on, stop when something else moves it,
* phone-home guard: while all of that runs (and for 90 s in total, so
  Pollen's 60 s telemetry flush and shutdown flush are included), every
  network call the daemon process makes is recorded with strace. Offline
  mode means only local traffic: the robot's own ports, mDNS discovery on
  the local network. Anything else (an internet address, a DNS lookup, a
  proxy) fails the check and is listed.

    python fork/ci/daemon_check.py                 # full check (Linux, needs strace)
    python fork/ci/daemon_check.py --no-trace      # skip the phone-home guard
    python fork/ci/daemon_check.py --seconds 30    # shorter run (local testing)
    python fork/ci/daemon_check.py --online        # self-test: Pollen's online mode must FAIL the guard

Exit code 0 when everything passes. Writes a Markdown report to
$GITHUB_STEP_SUMMARY and keeps the daemon log and trace in --out.
"""

from __future__ import annotations

import argparse
import codecs
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

API_PORT = 8000
SIGNALLING_PORT = 8443
TOKEN = "fork-ci-" + "x" * 32
MDNS_PORT = 5353


# --------------------------------------------------------------------- helpers


@dataclass
class Result:
    """One check and how it went."""

    name: str
    ok: bool
    detail: str = ""


@dataclass
class Report:
    """All the checks of one run."""

    results: list[Result] = field(default_factory=list)

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        """Record and print one result."""
        self.results.append(Result(name, ok, detail))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""), flush=True)
        return ok

    def run(self, name: str, fn: Callable[[], tuple[bool, str]]) -> bool:
        """Run a check function; an exception counts as a failure."""
        try:
            ok, detail = fn()
        except Exception as e:  # a crashed check is a failed check
            ok, detail = False, f"{type(e).__name__}: {e}"
        return self.check(name, ok, detail)

    @property
    def ok(self) -> bool:
        """Whether every check passed."""
        return all(r.ok for r in self.results)


def http(method: str, host: str, path: str, *, port: int = API_PORT, headers: dict[str, str] | None = None,
         body: Any = None, timeout: float = 10.0) -> tuple[int, Any]:
    """Return (status, parsed JSON or text). Never raises for HTTP errors."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://{host}:{port}{path}", data=data, method=method)
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    # Talk to the robot directly, never through a proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    try:
        return status, json.loads(raw or b"null")
    except ValueError:
        return status, raw.decode(errors="replace")


def lan_ip() -> str | None:
    """Return this machine's address on its network (not loopback), or None."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.254.254.254", 1))  # UDP connect sends nothing
            ip = s.getsockname()[0]
        except OSError:
            return None
    return None if ip.startswith("127.") else ip


def own_addresses() -> set[str]:
    """Return every address of this machine."""
    addrs = {"127.0.0.1", "::1"}
    try:
        out = subprocess.run(["ip", "-o", "addr"], capture_output=True, text=True, timeout=5).stdout
        addrs |= {m.split("/")[0] for m in re.findall(r"inet6? ([0-9a-fA-F.:]+/\d+)", out)}
    except (OSError, subprocess.SubprocessError):
        pass
    ip = lan_ip()
    if ip:
        addrs.add(ip)
    return addrs


def wait_until(fn: Callable[[], bool], timeout: float, step: float = 0.5) -> bool:
    """Poll ``fn`` until it returns True or the time runs out."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


# -------------------------------------------------------------- the checks


def check_token(report: Report, ip: str | None) -> None:
    """Check the access token on the REST API and the signalling port."""
    print("Access token", flush=True)
    report.run("robot itself (loopback) gets in without the token",
               lambda: (lambda s: (s == 200, f"HTTP {s}"))(http("GET", "127.0.0.1", "/api/daemon/status")[0]))
    if ip is None:
        report.check("other machine without the token is refused", False,
                     "this machine has no network address to test from")
        return
    report.run("other machine without the token is refused",
               lambda: (lambda s: (s == 401, f"HTTP {s}"))(http("GET", ip, "/api/daemon/status")[0]))
    report.run("other machine with a wrong token is refused",
               lambda: (lambda s: (s == 401, f"HTTP {s}"))(
                   http("GET", ip, "/api/daemon/status", headers={"Authorization": "Bearer wrong"})[0]))
    report.run("other machine with the token (Authorization: Bearer) gets in",
               lambda: (lambda s: (s == 200, f"HTTP {s}"))(
                   http("GET", ip, "/api/daemon/status", headers={"Authorization": f"Bearer {TOKEN}"})[0]))
    report.run("other machine with the token (X-Reachy-Token) gets in",
               lambda: (lambda s: (s == 200, f"HTTP {s}"))(
                   http("GET", ip, "/api/daemon/status", headers={"X-Reachy-Token": TOKEN})[0]))

    def signalling() -> tuple[bool, str]:
        # A WebSocket handshake without the token must not be accepted (101).
        with socket.create_connection((ip, SIGNALLING_PORT), timeout=5) as s:
            s.sendall((f"GET / HTTP/1.1\r\nHost: {ip}:{SIGNALLING_PORT}\r\nUpgrade: websocket\r\n"
                       "Connection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                       "Sec-WebSocket-Version: 13\r\n\r\n").encode())
            s.settimeout(5)
            try:
                first = s.recv(200).decode(errors="replace").split("\r\n")[0]
            except (socket.timeout, ConnectionResetError):
                first = "(closed)"
        return (" 101 " not in first, first or "(closed)")

    report.run("signalling port refuses another machine without the token", signalling)


def check_moves(report: Report) -> None:
    """Check that a goto reaches its target."""
    print("Moves", flush=True)

    def goto() -> tuple[bool, str]:
        target = [0.6, -0.6]
        status, _ = http("POST", "127.0.0.1", "/api/move/goto", body={"antennas": target, "duration": 0.5})
        if status != 200:
            return False, f"goto refused: HTTP {status}"
        reached: list[float] = []

        def there() -> bool:
            nonlocal reached
            _, pos = http("GET", "127.0.0.1", "/api/state/present_antenna_joint_positions")
            reached = list(pos)
            return all(abs(a - b) < 0.05 for a, b in zip(reached, target))

        ok = wait_until(there, 10)
        return ok, f"antennas at {[round(x, 2) for x in reached]}, wanted {target}"

    report.run("goto moves the antennas to the target", goto)


def check_idle(report: Report) -> None:
    """Check the idle behaviours end to end."""
    print("Idle behaviours", flush=True)

    def default_off() -> tuple[bool, str]:
        status, body = http("GET", "127.0.0.1", "/api/idle")
        if status != 200:
            return False, f"HTTP {status}"
        return body["settings"]["enabled"] is False, f"enabled={body['settings']['enabled']}"

    report.run("idle behaviours are off by default", default_off)

    def starts() -> tuple[bool, str]:
        status, body = http("PUT", "127.0.0.1", "/api/idle",
                            body={"enabled": True, "start_after_s": 5, "pace": "lively"})
        if status != 200:
            return False, f"switching on refused: HTTP {status} {body}"
        last: dict[str, Any] = {}

        def moving() -> bool:
            nonlocal last
            last = http("GET", "127.0.0.1", "/api/idle")[1]["status"]
            return last.get("state") == "moving"

        if not wait_until(moving, 25):
            return False, f"never started moving: {last}"
        _, a = http("GET", "127.0.0.1", "/api/state/present_antenna_joint_positions")
        time.sleep(2.0)
        _, b = http("GET", "127.0.0.1", "/api/state/present_antenna_joint_positions")
        _, h1 = http("GET", "127.0.0.1", "/api/state/present_head_pose")
        moved = any(abs(x - y) > 1e-3 for x, y in zip(a, b))
        return moved, f"state={last.get('state')}, antennas {[round(x, 3) for x in a]} -> {[round(x, 3) for x in b]}"

    report.run("switched on, the robot starts moving by itself when idle", starts)

    def yields() -> tuple[bool, str]:
        http("POST", "127.0.0.1", "/api/move/goto", body={"antennas": [0.0, 0.0], "duration": 0.5})
        last: dict[str, Any] = {}

        def stopped() -> bool:
            nonlocal last
            last = http("GET", "127.0.0.1", "/api/idle")[1]["status"]
            return last.get("state") != "moving"

        ok = wait_until(stopped, 5, step=0.2)
        return ok, f"after a goto: state={last.get('state')} ({last.get('reason')})"

    report.run("idle stops as soon as something else moves the robot", yields)

    def switch_off() -> tuple[bool, str]:
        status, body = http("PUT", "127.0.0.1", "/api/idle", body={"enabled": False})
        if status != 200:
            return False, f"HTTP {status} {body}"
        last: dict[str, Any] = {}

        def off() -> bool:  # the engine applies it on its next tick
            nonlocal last
            last = http("GET", "127.0.0.1", "/api/idle")[1]["status"]
            return last.get("state") == "off"

        return wait_until(off, 5, step=0.2), f"state={last.get('state')}"

    report.run("switching idle off works", switch_off)


# ------------------------------------------------------ phone-home analysis


SOCKADDR = re.compile(
    r"(?P<call>connect|sendto|sendmsg|sendmmsg|bind)\(.*?sa_family=AF_INET6?, "
    r"sin6?_port=htons\((?P<port>\d+)\),.*?(?:inet_addr\(\"(?P<v4>[^\"]+)\"\)|inet_pton\(AF_INET6, \"(?P<v6>[^\"]+)\"\))"
)
PAYLOAD = re.compile(r"\(\d+, \"((?:[^\"\\]|\\.)*)\"")


def dns_name(line: str) -> str | None:
    """Best effort: the host name asked for in a DNS query that strace printed."""
    m = PAYLOAD.search(line)
    if not m:
        return None
    try:
        raw = codecs.escape_decode(m.group(1).encode())[0]
    except Exception:
        return None
    labels, i = [], 12
    while i < len(raw) and raw[i]:
        n = raw[i]
        labels.append(raw[i + 1:i + 1 + n].decode(errors="replace"))
        i += 1 + n
    return ".".join(labels) or None


def analyse_trace(path: Path, own: set[str]) -> tuple[list[str], dict[str, int]]:
    """Return (problems, allowed traffic counts) from an strace log."""
    lines = path.read_text(errors="replace").splitlines()
    bound_ports: set[int] = set()
    calls = []
    for line in lines:
        m = SOCKADDR.search(line)
        if not m:
            continue
        port = int(m["port"])
        addr = m["v4"] or m["v6"]
        if m["call"] == "bind":
            bound_ports.add(port)
            continue
        if m["call"] in ("sendmsg", "sendmmsg") and "msg_name" not in line:
            continue  # connected socket: its connect() was already seen
        calls.append((m["call"], addr, port, line))

    problems: dict[str, int] = {}
    allowed: dict[str, int] = {}
    for call, addr, port, line in calls:
        ip = ipaddress.ip_address(addr)
        where = f"{addr}:{port}"
        if port == 53:
            name = dns_name(line)
            key = f"DNS lookup{' of ' + name if name else ''} (to {where})"
            problems[key] = problems.get(key, 0) + 1
        elif ip.is_multicast and port in (MDNS_PORT, 0):
            allowed["mDNS discovery on the local network"] = allowed.get("mDNS discovery on the local network", 0) + 1
        elif addr in own and port == MDNS_PORT:
            allowed["mDNS discovery on the local network"] = allowed.get("mDNS discovery on the local network", 0) + 1
        elif ip.is_loopback or addr in own:
            if port in bound_ports or port in (API_PORT, SIGNALLING_PORT):
                key = f"the robot's own services ({where})"
                allowed[key] = allowed.get(key, 0) + 1
            else:
                key = f"{where}: a local port the daemon didn't open (a proxy or another program)"
                problems[key] = problems.get(key, 0) + 1
        elif ip.is_unspecified:
            continue
        else:
            key = f"{where} ({call})"
            problems[key] = problems.get(key, 0) + 1
    return [f"{k}  x{v}" for k, v in sorted(problems.items())], allowed


# ------------------------------------------------------------------ main


def write_summary(report: Report, problems: list[str] | None, allowed: dict[str, int], traced: bool) -> None:
    """Write the results to the GitHub job summary, when there is one."""
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if not target:
        return
    md = ["### Simulated robot", "", "| check | result |", "|---|---|"]
    for r in report.results:
        md.append(f"| {r.name} | {'✅' if r.ok else '❌'} {r.detail.replace('|', '/')} |")
    md += ["", "### Phone-home guard"]
    if not traced:
        md.append("Not run (no strace).")
    elif problems:
        md += ["❌ The daemon tried to reach outside the local network in offline mode:", ""]
        md += [f"- `{p}`" for p in problems]
    else:
        md.append("✅ No outside network traffic in offline mode.")
        if allowed:
            md += ["", "Local traffic seen: " + ", ".join(f"{k} ×{v}" for k, v in allowed.items())]
    with open(target, "a", encoding="utf-8") as fh:
        fh.write("\n".join(md) + "\n")


def main() -> int:
    """Run the simulated robot and every check."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--seconds", type=float, default=90, help="minimum time the daemon runs (default 90)")
    parser.add_argument("--no-trace", action="store_true", help="skip the phone-home guard (no strace)")
    parser.add_argument("--out", default="fork-ci-output", help="folder for the daemon log and trace")
    parser.add_argument("--daemon", default=None, help="daemon command (default: reachy-mini-daemon next to python)")
    parser.add_argument("--online", action="store_true",
                        help="turn offline mode OFF (Pollen's behaviour): the phone-home guard must then fail")
    args = parser.parse_args()

    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    trace_file, log_file = out / "network-trace.log", out / "daemon.log"
    traced = not args.no_trace
    if traced and not shutil.which("strace"):
        print("strace is not installed: install it, or pass --no-trace", file=sys.stderr)
        return 2

    daemon = args.daemon or str(Path(sys.executable).with_name("reachy-mini-daemon"))
    if not Path(daemon).exists():
        daemon_cmd = [sys.executable, "-m", "reachy_mini.daemon.app.main"]
    else:
        daemon_cmd = [daemon]
    daemon_cmd += ["--mockup-sim", "--headless", "--fastapi-host", "0.0.0.0", "--fastapi-port", str(API_PORT)]
    if traced:
        daemon_cmd = ["strace", "-f", "-qq", "-o", str(trace_file), "-s", "300",
                      "-e", "trace=connect,sendto,sendmsg,sendmmsg,bind"] + daemon_cmd

    home = Path(tempfile.mkdtemp(prefix="fork-ci-home-"))
    env = {k: v for k, v in os.environ.items() if k != "REACHY_MINI_OFFLINE"}  # the fork's default: offline
    env.update(HOME=str(home), REACHY_MINI_ACCESS_TOKEN=TOKEN, MUJOCO_GL="disable", PYTHONUNBUFFERED="1")
    if args.online:
        env["REACHY_MINI_OFFLINE"] = "0"

    print("Starting the simulated robot:", " ".join(daemon_cmd), flush=True)
    started = time.monotonic()
    with open(log_file, "w") as log:
        proc = subprocess.Popen(daemon_cmd, env=env, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)
    report = Report()
    try:
        up = wait_until(lambda: http("GET", "127.0.0.1", "/api/daemon/status", timeout=2)[0] == 200, 90)
        if not report.check("simulated robot starts", up, "" if up else f"no answer on port {API_PORT}, see daemon.log"):
            return finish(report, None, {}, traced, proc, log_file)
        # Give media + signalling a moment to come up before checking port 8443.
        wait_until(lambda: socket.create_connection(("127.0.0.1", SIGNALLING_PORT), timeout=1).close() is None, 30)
        check_token(report, lan_ip())
        check_moves(report)
        check_idle(report)
        remaining = args.seconds - (time.monotonic() - started)
        if remaining > 0:
            print(f"Keeping the robot running {remaining:.0f} s more (telemetry flushes every 60 s) …", flush=True)
            time.sleep(remaining)
    finally:
        stop(proc)

    problems: list[str] | None = None
    allowed: dict[str, int] = {}
    if traced:
        print("Phone-home guard", flush=True)
        problems, allowed = analyse_trace(trace_file, own_addresses())
        report.check("no outside network traffic in offline mode", not problems,
                     "; ".join(problems) if problems else "local traffic only: " + ", ".join(allowed) or "none")
    return finish(report, problems, allowed, traced, None, log_file)


def stop(proc: subprocess.Popen) -> None:
    """Stop the daemon gracefully, then by force."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGINT)  # graceful: lets telemetry try its final flush
        proc.wait(timeout=30)
    except (subprocess.TimeoutExpired, ProcessLookupError):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


def finish(report: Report, problems: list[str] | None, allowed: dict[str, int], traced: bool,
           proc: subprocess.Popen | None, log_file: Path) -> int:
    """Stop the daemon if needed, report, and return the exit code."""
    if proc is not None:
        stop(proc)
    write_summary(report, problems, allowed, traced)
    if not report.ok:
        print(f"\nFAILED. Daemon log: {log_file}", flush=True)
        print("--- last lines of the daemon log ---")
        print("\n".join(log_file.read_text(errors="replace").splitlines()[-25:]))
        return 1
    print("\nAll checks passed.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
