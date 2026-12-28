#!/usr/bin/env python3
"""Fork check: every outside address in the code must be known and explained.

Scans the daemon and SDK sources (Python and TypeScript) for internet
addresses: URLs (http, https, ws, wss), STUN/TURN servers, quoted host names
and public IP numbers. Each one must be listed in ``outside_addresses.txt``
(next to this script) with the reason it is harmless, e.g. "only with remote
access turned on" or "a link in a comment".

When Pollen adds code that talks to a new server, this check fails and names
the file and line, so a sync from upstream can never add a phone-home call
without someone looking at it first.

    python fork/ci/outside_addresses.py            # check (exit 1 on new addresses)
    python fork/ci/outside_addresses.py --list     # every address and where it is

Writes a Markdown report to $GITHUB_STEP_SUMMARY when that is set.
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ALLOWED_FILE = Path(__file__).with_name("outside_addresses.txt")

# What is scanned: the code that runs on the robot and in the SDKs.
SCAN = [
    ("src/reachy_mini", ("*.py",)),
    ("ts/lib", ("*.ts",)),
    ("ts", ("reachy-mini-sdk.ts",)),
]
SKIP_PARTS = {"node_modules", "__pycache__", "dist", "tests"}
SKIP_SUFFIXES = (".test.ts", ".spec.ts")

URL = re.compile(r"\b(?:https?|wss?)://([A-Za-z0-9._~%-]+)", re.I)
ICE = re.compile(r"\b(?:stuns?|turns?):([A-Za-z0-9.-]+\.[A-Za-z]{2,})", re.I)
# A host name on its own inside quotes ("api.example.com"), not part of a URL.
QUOTED_HOST = re.compile(
    r"""["'`]([a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|io|co|space|dev|ai|app|cloud|fr|me|sh|hf\.co|workers\.dev))["'`/:]""",
    re.I,
)
IPV4 = re.compile(r"(?<![\d.])((?:\d{1,3}\.){3}\d{1,3})(?![\d.])")

# Never "outside": the robot itself, the local network, multicast, examples.
LOCAL_NAMES = {"localhost", "0.0.0.0", "...", "reachy-mini.local", "reachy_mini.local"}
LOCAL_SUFFIXES = (".local", ".localhost", ".lan", ".internal", ".example", ".invalid", ".test")


def is_outside(host: str) -> bool:
    """Return True when ``host`` is on the internet, not this robot or the local network."""
    host = host.strip().lower().rstrip(".")
    if not host or host in LOCAL_NAMES or host.endswith(LOCAL_SUFFIXES):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # A name: only count it if it looks like a real domain.
        return "." in host and not host.replace(".", "").isdigit() and not host.startswith(".")
    return ip.is_global and not ip.is_multicast


def files() -> list[Path]:
    """Return the source files to scan."""
    found: list[Path] = []
    for folder, patterns in SCAN:
        base = ROOT / folder
        for pattern in patterns:
            glob = base.rglob(pattern) if folder != "ts" else base.glob(pattern)
            for path in glob:
                rel = path.relative_to(ROOT)
                if SKIP_PARTS & set(rel.parts) or path.name.endswith(SKIP_SUFFIXES):
                    continue
                found.append(path)
    return sorted(set(found))


def addresses_in(line: str) -> set[str]:
    """Return the outside addresses mentioned on one line."""
    hosts: set[str] = set()
    for match in URL.finditer(line):
        hosts.add(match.group(1).split(":")[0])
    for match in ICE.finditer(line):
        hosts.add(match.group(1))
    for match in QUOTED_HOST.finditer(line):
        hosts.add(match.group(1))
    for match in IPV4.finditer(line):
        candidate = match.group(1)
        try:
            ipaddress.ip_address(candidate)
        except ValueError:
            continue  # a version number like 1.2.3.4 that isn't an IP
        hosts.add(candidate)
    return {h.lower().rstrip(".") for h in hosts if is_outside(h)}


def scan() -> dict[str, list[str]]:
    """Return {address: ["file:line", ...]}."""
    where: dict[str, list[str]] = defaultdict(list)
    for path in files():
        rel = path.relative_to(ROOT).as_posix()
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            for host in addresses_in(line):
                where[host].append(f"{rel}:{number}")
    return dict(where)


def allowed() -> dict[str, str]:
    """Return {address: reason} from outside_addresses.txt."""
    result: dict[str, str] = {}
    for raw in ALLOWED_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        host, _, reason = line.partition("#")
        host = host.strip().lower()
        if not reason.strip():
            raise SystemExit(f"{ALLOWED_FILE.name}: '{host}' needs a reason after '#'")
        result[host] = reason.strip()
    return result


def summary(text: str) -> None:
    """Append Markdown to the GitHub job summary, when there is one."""
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")


def main() -> int:
    """Check the code against the list of known addresses."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--list", action="store_true", help="print every address and where it is")
    args = parser.parse_args()

    found = scan()
    if args.list:
        for host in sorted(found):
            print(f"{host}\n    " + "\n    ".join(found[host]))
        return 0

    known = allowed()
    new = {h: found[h] for h in sorted(found) if h not in known}
    gone = sorted(h for h in known if h not in found)

    if gone:
        print("No longer in the code (can be removed from outside_addresses.txt): " + ", ".join(gone))
    if not new:
        print(f"OK: {len(found)} outside addresses in the code, all known.")
        summary(f"### Outside addresses\nOK: {len(found)} addresses in the code, all known and explained.")
        return 0

    lines = ["NEW outside addresses in the code. Check what each one does, make sure offline mode",
             "blocks it (or that it only runs when the user turns something on), then add it to",
             "fork/ci/outside_addresses.txt with the reason:", ""]
    for host, places in new.items():
        lines.append(f"  {host}")
        lines.extend(f"      {place}" for place in places[:10])
    print("\n".join(lines))
    md = ["### Outside addresses: NEW ones need a look", "",
          "Pollen's code now mentions these servers. Check each one is blocked in offline mode, "
          "then add it to `fork/ci/outside_addresses.txt` with the reason.", "",
          "| address | where |", "|---|---|"]
    md += [f"| `{h}` | {'<br>'.join(f'`{p}`' for p in places[:5])} |" for h, places in new.items()]
    summary("\n".join(md))
    return 1


if __name__ == "__main__":
    sys.exit(main())
