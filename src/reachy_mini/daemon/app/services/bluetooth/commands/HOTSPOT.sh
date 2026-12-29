#!/usr/bin/env bash

# Asked for: the daemon keeps the hotspot on until the robot restarts (wifi_watch.py).
touch /run/reachy-mini-hotspot-chosen
nmcli device disconnect wlan0
sleep 5
rfkill unblock wifi
systemctl restart reachy-mini-daemon.service 

