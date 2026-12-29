"""The robot's own hotspot when its Wi-Fi is gone, and the way back to Wi-Fi."""

import subprocess
from threading import Lock
from types import SimpleNamespace as NS

import pytest

from reachy_mini.daemon.app import wifi_watch as ww


class FakeRobot:
    """NetworkManager with one Wi-Fi chip, a clock, and networks that come and go."""

    def __init__(self, known=("Home",), around=("Home",), sees_as_hotspot=True):
        self.now = 1000.0
        self.known = {n: {"802-11-wireless.ssid": n} for n in known}
        self.around = set(around)
        self.sees_as_hotspot = sees_as_hotspot
        self.password_ok = True
        self.on = None
        self.wired = False
        self.log = []
        self.device = self._Device(self)
        self.connection = self._Connection(self)

    def sleep(self, s):
        self.now += s

    def hotspot(self):
        self.log.append("hotspot")
        self.on = ww.HOTSPOT

    class _Device:
        def __init__(self, r):
            self.r = r

        def __call__(self):
            state = "connected" if self.r.on else "disconnected"
            devices = [NS(device="wlan0", device_type="wifi", state=state, connection=self.r.on)]
            if self.r.wired:
                devices.append(NS(device="eth0", device_type="ethernet", state="connected", connection="Wired"))
            return devices

        def wifi_rescan(self):
            pass

        def wifi(self):
            own = [NS(ssid="reachy-mini-ap", in_use=True)] if self.r.on == ww.HOTSPOT else []
            if own and not self.r.sees_as_hotspot:
                return own
            return own + [NS(ssid=s, in_use=False) for s in sorted(self.r.around)]

    class _Connection:
        def __init__(self, r):
            self.r = r

        def __call__(self):
            return [NS(name=n, conn_type="wifi") for n in (*self.r.known, ww.HOTSPOT)]

        def show(self, name):
            return self.r.known[name]

        def down(self, name):
            self.r.log.append("hotspot off")
            self.r.on = None

        def up(self, name, wait=None):
            self.r.log.append(f"try {name}")
            self.r.on = None
            if name not in self.r.around or not self.r.password_ok:
                raise RuntimeError("no")
            self.r.on = name


def make(robot, tmp_path, joined=lambda: False):
    return ww.WifiWatch(robot, Lock(), robot.hotspot, devices=robot.device, joined=joined, chosen_mark=tmp_path / "mark",
                        sleep=robot.sleep, clock=lambda: robot.now)


def run(watch, robot, minutes):
    end = robot.now + minutes * 60
    while robot.now < end:
        robot.sleep(ww.TICK_S)
        watch.tick()


def test_wifi_gone_hotspot_after_three_minutes_and_back(tmp_path):
    robot = FakeRobot()
    watch = make(robot, tmp_path)
    robot.on = "Home"
    run(watch, robot, 10)
    assert robot.log == []
    robot.on, robot.around = None, set()  # the router is off
    run(watch, robot, 2.5)
    assert robot.log == []  # a short drop is NetworkManager's to mend
    run(watch, robot, 1.5)
    assert robot.on == ww.HOTSPOT
    run(watch, robot, 20)
    assert robot.on == ww.HOTSPOT
    robot.around = {"Home"}
    run(watch, robot, 6)
    assert robot.on == "Home"


def test_started_before_the_router(tmp_path):
    """After a power cut the hotspot is on already; it used to stay until a restart."""
    robot = FakeRobot()
    robot.on = ww.HOTSPOT
    run(make(robot, tmp_path), robot, 2)
    assert robot.on == "Home"


@pytest.mark.parametrize("around,on", [({"Home"}, "Home"), (set(), ww.HOTSPOT)])
def test_a_chip_that_sees_nothing_while_it_is_a_hotspot(tmp_path, around, on):
    robot = FakeRobot(around=around, sees_as_hotspot=False)
    robot.on = ww.HOTSPOT
    run(make(robot, tmp_path), robot, 2)
    assert "hotspot off" in robot.log and robot.on == on


def test_nobody_is_cut_off(tmp_path):
    robot = FakeRobot()
    robot.on = ww.HOTSPOT
    someone = [True]
    watch = make(robot, tmp_path, joined=lambda: someone[0])
    run(watch, robot, 30)
    assert robot.log == [] and robot.on == ww.HOTSPOT
    someone[0] = False
    run(watch, robot, 2)
    assert robot.on == "Home"


def test_a_hotspot_somebody_asked_for_stays(tmp_path):
    robot = FakeRobot()
    robot.on = ww.HOTSPOT
    watch = make(robot, tmp_path)
    watch.chosen = True
    run(watch, robot, 30)
    assert robot.on == ww.HOTSPOT
    watch.chosen = False
    (tmp_path / "mark").touch()  # over Bluetooth
    run(watch, robot, 30)
    assert robot.on == ww.HOTSPOT


def test_a_changed_password_is_tried_less_and_less(tmp_path):
    robot = FakeRobot()
    robot.password_ok = False
    robot.on = ww.HOTSPOT
    watch = make(robot, tmp_path)
    run(watch, robot, 180)
    assert robot.on == ww.HOTSPOT
    assert 4 <= robot.log.count("try Home") <= 9
    robot.password_ok = True
    run(watch, robot, 31)
    assert robot.on == "Home"


def test_what_it_leaves_alone(tmp_path):
    # Nothing known to go back to: the hotspot isn't interrupted.
    robot = FakeRobot(known=())
    robot.on = ww.HOTSPOT
    run(make(robot, tmp_path), robot, 30)
    assert robot.log == []
    # A network that isn't to be joined by itself.
    robot = FakeRobot()
    robot.known["Home"]["connection.autoconnect"] = "no"
    robot.on = ww.HOTSPOT
    run(make(robot, tmp_path), robot, 30)
    assert robot.log == []
    # On a cable the robot can be reached already.
    robot = FakeRobot(around=())
    robot.wired = True
    run(make(robot, tmp_path), robot, 30)
    assert robot.log == []
    # Somebody is changing the Wi-Fi.
    robot = FakeRobot(around=())
    watch = make(robot, tmp_path)
    watch.lock.acquire()
    run(watch, robot, 30)
    assert robot.log == []


def test_someone_joined(monkeypatch):
    def answers(**out):
        def run_(cmd, **_kw):
            text = out.get(cmd[0].rsplit("/", 1)[-1], "")
            return NS(returncode=0 if text is not None else 1, stdout=text or "")
        return run_

    monkeypatch.setattr(ww.shutil, "which", lambda _n: "/usr/sbin/iw")
    assert ww.someone_joined(answers(iw="Station 02:00:00:00:00:01 (on wlan0)"))
    assert not ww.someone_joined(answers(iw=""))
    # No answer from iw: whoever was seen on the hotspot is asked.
    seen = "10.42.0.7 lladdr 02:00:00:00:00:01 STALE\n"
    assert ww.someone_joined(answers(iw=None, ip=seen, ping="ok"))
    assert not ww.someone_joined(answers(iw=None, ip=seen, ping=None))

    def broken(*_a, **_kw):
        raise subprocess.TimeoutExpired("iw", 10)

    assert ww.someone_joined(broken)  # in doubt, nobody is cut off


def test_devices_are_read_without_sudo():
    asked = []

    def run_(cmd, **_kw):
        asked.append(cmd)
        return NS(stdout="wlan0:wifi:connected:My\\:Home\nlo:loopback:connected (externally):lo\neth0:ethernet:unavailable:\n")

    wlan, _lo, eth = ww.devices(run_)
    assert (wlan.device, wlan.device_type, wlan.state, wlan.connection) == ("wlan0", "wifi", "connected", "My:Home")
    assert eth.device_type == "ethernet" and eth.connection == ""
    assert asked[0][0] == "nmcli"
