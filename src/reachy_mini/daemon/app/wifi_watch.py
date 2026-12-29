"""Reach the robot again when its Wi-Fi is gone, and get it back on Wi-Fi by itself.

The daemon turns the robot's own hotspot on at start-up when no known network
connects. Without this watcher that is the only moment it looks: a robot that loses
its Wi-Fi later can't be reached, and one that started before the router did (a power
cut) stays on its hotspot until the next restart.

* No Wi-Fi for ``HOTSPOT_AFTER_S``: turn the hotspot on.
* On the hotspot, with nobody using it: look for a known network now and then, and
  go back to it.

A hotspot somebody asked for (the API, or the Bluetooth command) stays on until the
robot restarts.
"""

import logging
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

logger = logging.getLogger(__name__)

HOTSPOT = "Hotspot"  # the connection's name, see routers/wifi_config.py
INTERFACE = "wlan0"
#: Written by commands/HOTSPOT.sh (as root). In /run, so a restart of the robot forgets it.
CHOSEN_MARK = Path("/run/reachy-mini-hotspot-chosen")

TICK_S = 15.0
HOTSPOT_AFTER_S = 180.0  # without Wi-Fi for this long: hotspot on
FIRST_LOOK_S = 60.0  # after the hotspot came on; the router may just be starting too
LOOK_EVERY_S = 300.0
LOOK_AT_MOST_EVERY_S = (
    1800.0  # a known network that keeps refusing (a changed password)
)
SCAN_SETTLE_S = 5.0
CONNECT_WAIT_S = 30


def devices(run: Callable[..., Any] = subprocess.run) -> list[Any]:
    """Return the network devices, like ``nmcli.device()`` but without sudo.

    Asked four times a minute: through sudo every question fills the robot's log.
    """
    r = run(
        ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    found = []
    for line in r.stdout.splitlines():
        # ':' inside a name is written as '\\:'.
        parts = [p.replace("\0", ":") for p in line.replace("\\:", "\0").split(":")]
        if len(parts) >= 4:
            found.append(
                SimpleNamespace(
                    device=parts[0],
                    device_type=parts[1],
                    state=parts[2],
                    connection=parts[3],
                )
            )
    return found


def someone_joined(run: Callable[..., Any] = subprocess.run) -> bool:
    """Whether a phone or computer is on the hotspot. In doubt, yes: don't cut anyone off."""
    iw = shutil.which("iw") or next(
        (p for p in ("/usr/sbin/iw", "/sbin/iw") if Path(p).exists()), None
    )
    try:
        if iw:
            r = run(
                [iw, "dev", INTERFACE, "station", "dump"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if r.returncode == 0:
                return "Station " in r.stdout
        # Without iw: does any address that was seen on the hotspot still answer?
        r = run(
            ["ip", "-4", "neigh", "show", "dev", INTERFACE],
            capture_output=True,
            text=True,
            timeout=10,
        )
        for line in r.stdout.splitlines():
            if not line.strip() or "FAILED" in line or "INCOMPLETE" in line:
                continue
            ping = ["ping", "-c", "1", "-W", "2", line.split()[0]]
            if run(ping, capture_output=True, timeout=10).returncode == 0:
                return True
        return False
    except (OSError, subprocess.SubprocessError) as e:
        logger.debug("couldn't tell whether someone is on the hotspot: %s", e)
        return True


class WifiWatch:
    """Decides, a few times a minute, between the known networks and the hotspot."""

    def __init__(
        self,
        nmcli: Any,
        lock: Any,
        hotspot_up: Callable[[], None],
        *,
        devices: Callable[[], list[Any]] = devices,
        joined: Callable[[], bool] = someone_joined,
        chosen_mark: Path = CHOSEN_MARK,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Watch through *nmcli*; *lock* is held by whoever is changing the Wi-Fi."""
        self.nmcli = nmcli
        self.lock = lock
        self.hotspot_up = hotspot_up
        self.devices = devices
        self.joined = joined
        self.chosen_mark = chosen_mark
        self.sleep = sleep
        self.clock = clock
        self.chosen = False  # somebody asked for the hotspot
        self._lost_at: float | None = None
        self._next_look: float | None = None
        self._refused = 0
        self._on_wifi_at = 0.0  # wall clock, to compare with the mark's file time

    # ---------------------------------------------------------------- what is there

    def link(self) -> str:
        """``wifi``, ``hotspot`` or ``none`` (also while still connecting)."""
        for d in self.devices():
            if d.device_type == "wifi" and d.state == "connected":
                return "hotspot" if d.connection == HOTSPOT else "wifi"
        return "none"

    def _wired(self) -> bool:
        return any(
            d.device_type == "ethernet"
            and d.state == "connected"
            and d.device.startswith(("eth", "en"))
            for d in self.devices()
        )

    def _known(self) -> list[dict[str, Any]]:
        """Return the saved networks the robot may join by itself, the preferred ones first."""
        known = []
        for c in self.nmcli.connection():
            if c.conn_type != "wifi" or c.name == HOTSPOT:
                continue
            try:
                d = self.nmcli.connection.show(c.name)
            except Exception as e:  # noqa: BLE001 - removed meanwhile
                logger.debug("couldn't read the network %r: %s", c.name, e)
                continue
            if d.get("connection.autoconnect") == "no":
                continue
            if d.get("802-11-wireless.mode") == "ap":
                continue
            try:
                priority = int(d.get("connection.autoconnect-priority") or 0)
            except ValueError:
                priority = 0
            known.append(
                {
                    "name": c.name,
                    "ssid": d.get("802-11-wireless.ssid") or c.name,
                    "hidden": d.get("802-11-wireless.hidden") == "yes",
                    "priority": priority,
                }
            )
        return sorted(known, key=lambda k: -k["priority"])

    def _seen(self) -> set[str]:
        """Names of the networks around, without the robot's own."""
        try:
            self.nmcli.device.wifi_rescan()
        except Exception as e:  # noqa: BLE001 - one may be running already
            logger.debug("rescan: %s", e)
        self.sleep(SCAN_SETTLE_S)
        return {w.ssid for w in self.nmcli.device.wifi() if w.ssid and not w.in_use}

    def _asked_for(self) -> bool:
        """Whether somebody asked for the hotspot since the robot was last on Wi-Fi."""
        try:
            return self.chosen or self.chosen_mark.stat().st_mtime > self._on_wifi_at
        except OSError:
            return False

    # ---------------------------------------------------------------- acting

    def tick(self) -> None:
        """Look once, and act when it is time to."""
        if self.lock.locked():
            return  # somebody is changing the Wi-Fi right now
        now, link = self.clock(), self.link()
        if link == "wifi":
            self._lost_at = self._next_look = None
            self._refused = 0
            self.chosen = False
            self._on_wifi_at = time.time()
        elif link == "none":
            self._next_look = None
            if self._lost_at is None:
                self._lost_at = now
            elif now - self._lost_at >= HOTSPOT_AFTER_S and not self._wired():
                self._with_lock(self._start_hotspot)
        else:
            self._lost_at = None
            if self._asked_for():
                return
            if self._next_look is None:
                self._next_look = now + FIRST_LOOK_S
            elif now >= self._next_look:
                if self.joined():
                    self._next_look = now + FIRST_LOOK_S
                else:
                    self._with_lock(self._go_back)

    def _with_lock(self, do: Callable[[], None]) -> None:
        if not self.lock.acquire(blocking=False):
            return
        try:
            do()
        finally:
            self.lock.release()

    def _start_hotspot(self) -> None:
        logger.info("No Wi-Fi for a few minutes: turning the robot's own hotspot on.")
        self._lost_at = self.clock()  # should it fail: not again at once
        self.hotspot_up()

    def _go_back(self) -> None:
        """Join a known network again if there is one; the hotspot otherwise."""
        self._next_look = self.clock() + LOOK_EVERY_S
        known = self._known()
        if not known:
            return
        seen = self._seen()
        if not seen:
            # Many Wi-Fi chips see nothing while they are a hotspot themselves.
            self.nmcli.connection.down(HOTSPOT)
            seen = self._seen()
        there = [k for k in known if k["ssid"] in seen or k["hidden"]]
        for k in there:
            if self.link() == "wifi":  # it went back by itself
                break
            try:
                self.nmcli.connection.up(k["name"], wait=CONNECT_WAIT_S)
            except Exception as e:  # noqa: BLE001 - out of range, changed password …
                logger.info(
                    "Couldn't go back to a known Wi-Fi network: %s", type(e).__name__
                )
        link = self.link()
        if link == "wifi":
            logger.info("Back on Wi-Fi; the robot's own hotspot is off.")
            return
        if any(k["ssid"] in seen for k in there):
            self._refused += 1
            wait = LOOK_EVERY_S * 2 ** min(self._refused, 6)
            self._next_look = self.clock() + min(wait, LOOK_AT_MOST_EVERY_S)
        if link != "hotspot":
            self.hotspot_up()

    def run(self) -> None:
        """Watch for the life of the daemon."""
        while True:
            self.sleep(TICK_S)
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - never stop watching
                logger.warning("Wi-Fi watcher: %s", e)
