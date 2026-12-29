# About this fork

This is a community fork of [pollen-robotics/reachy_mini](https://github.com/pollen-robotics/reachy_mini)
(Apache License 2.0). Its goal: **run Reachy Mini entirely on your own network** —
no accounts, no cloud services, no telemetry.

Everything upstream still works; the changes below are additive or default-off
switches, and upstream is merged in regularly.

## What's different

### Offline mode for the daemon (on by default)

`REACHY_MINI_OFFLINE` defaults to on. The daemon then makes **no outbound
internet connections**:

| Upstream behaviour | In offline mode |
|---|---|
| Anonymous usage telemetry (PostHog), on by default | Never sent, and reported as *off* |
| Hugging Face central signaling relay (when an HF token is saved) | Not started unless you turn remote access on (below) — local WebRTC on port 8443 still works |
| TURN credentials fetched from a hosted service | Only from the relay you chose, with remote access on |
| WebRTC uses Google's public STUN server | No STUN server (LAN host candidates only) |
| Recorded-move datasets downloaded/refreshed from Hugging Face every 24 h | Not downloaded; the local cache is used (`HF_HUB_OFFLINE=1`) |
| App store listing and app-update checks against Hugging Face | Return nothing |
| Daemon self-update from PyPI / GitHub | Refused (HTTP 403) |
| `GET /` loads images from hosted Spaces | Plain local page |

Set `REACHY_MINI_OFFLINE=0` to get the upstream behaviour back.

### Access token (blocks other devices without it)

Give the daemon a token and every connection from **another device** must carry
it: the REST API, the WebSockets and the WebRTC signalling on port 8443.
Connections from the robot itself (apps running on it, the daemon's own
services) are never affected.

- The daemon reads `REACHY_MINI_ACCESS_TOKEN`, or the file
  `~/.config/reachy_mini/access_token` (or `$REACHY_MINI_ACCESS_TOKEN_FILE`).
  No token = upstream behaviour (open on the network), with a warning in the log.
- Clients send `Authorization: Bearer <token>`, `X-Reachy-Token: <token>` or
  `?token=<token>` (browsers' WebSockets can't set headers).
- Python SDK: `ReachyMini(host=..., token="...")` or `REACHY_MINI_ACCESS_TOKEN`.
- JavaScript SDK (local mode): `new ReachyMini({ signalingUrl, token })`.
- GStreamer's signalling server has no authentication of its own, so with a
  token it moves to `127.0.0.1:8444` and a small token-checking relay takes
  port 8443.

[Reachy Mini Local Studio](https://github.com/MisterRat/Reachy_Mini_Local_Studio)
creates a random token when it installs this daemon, shows it with a Copy button,
and can replace it later.

### Remote access: your choice of relay (off by default)

To reach the robot from outside its network, the daemon can connect *out* to a
relay. `~/.config/reachy_mini/relay.json` (written by Reachy Mini Local Studio,
or by hand) picks it:

| `provider` | Relay | Sign-in |
|---|---|---|
| `off` (default) | none: local network only | — |
| `huggingface` | Pollen's relay on Hugging Face + its TURN service (upstream behaviour) | the robot's Hugging Face login |
| `custom` | your own relay speaking the same protocol, e.g. the Cloudflare Worker shipped with [Reachy Mini Local Studio](https://github.com/MisterRat/Reachy_Mini_Local_Studio/blob/main/docs/remote-access-cloudflare.md) | `token`: the relay key (`<key>.<device>`) |

```json
{"provider": "custom", "url": "https://reachy-mini-relay.you.workers.dev",
 "token": "<relay key>.robot-1", "command_link": true}
```

Turning a relay on enables only that relay and its TURN/STUN servers: telemetry,
update checks and the Hugging Face app store stay off in offline mode. With
`custom`, TURN credentials come from `<url>/turn/credentials`, and the
**command link** (`<url>/robot/link`, an outgoing WebSocket) lets the relay pass
REST requests to the robot, which still checks its access token on each one.
Environment overrides: `REACHY_MINI_RELAY`, `REACHY_CENTRAL_URL`,
`REACHY_RELAY_TOKEN`, `REACHY_TURN_URL`, `REACHY_MINI_RELAY_STUN`,
`REACHY_MINI_COMMAND_LINK`. Code: `utils/relay_config.py`,
`media/command_link.py`.

### Idle behaviours (off by default)

Small movements while nobody is using the robot: breathing, looking around, the
antennas, and now and then a dance or other non-feeling move from the libraries
already on the robot. `GET`/`PUT /api/idle`, saved in `~/.config/reachy_mini/idle.json`.
Defaults: off; breathing, looking around and antennas ticked, dances not; calm pace,
start after 120 s, stop after 30 minutes. It idles only when the robot is awake and
nothing else is moving it; any other command stops it at once.

### Timers, alarms, reminders and lists

The robot keeps them itself (`daemon/agenda.py`, `/api/agenda`), so they work with every app
closed, without an AI server and without internet. Kept in `~/.config/reachy_mini/agenda.json`,
readable only by the robot's user. Finished timers and one-time reminders are deleted.

- Rings with its own chimes; stop with `POST /api/agenda/stop` or by **pushing an antenna** to the side
  (that push doesn't start the startup app). Snooze: `POST /api/agenda/snooze`.
- Something due while the robot was off for more than 5 minutes doesn't ring late: it is listed
  as `missed` until an app has told someone (`POST /api/agenda/items/<id>/told`), at most a week.
- Repeating ones follow the time zone they were made in, daylight saving included.

This is a convenience, not a safety or medicine alarm.

### Lighter on the robot

- **Face following pace**: smooth (10 a second), balanced (5, the default) or light (2):
  `GET`/`POST /api/media/tracking/rate`, saved on the robot.
- **Camera photo mode**: an app's camera reader converts a frame only when one is asked
  for (`REACHY_MINI_CAMERA_STREAM=1` converts every frame).
- **One photo over the REST API**: `GET /api/camera/photo` returns a JPEG of what the
  camera sees now (after a move in progress), without starting video. Nothing is kept.
  Off (HTTP 403) until allowed: `GET`/`PUT /api/camera/photo/allowed`, saved on the robot.
- **Video per viewer**: a viewer that hides the camera stops getting frames
  (`set_video` on the data channel), before its video encoder.

### Head movement with speech and sounds

Pollen's software moves the head along with what the robot says or plays. Here that is off until
chosen, and the choice is saved on the robot: `GET`/`POST /api/media/wobbling`.

### Its own hotspot when the Wi-Fi is gone
Pollen's software turns the robot's hotspot (`reachy-mini-ap`) on only when the robot starts
without Wi-Fi, and then leaves it on until the next restart. Here:

- After three minutes without Wi-Fi the hotspot comes on, also while the robot is running
  (not when it is on a cable).
- On the hotspot, the robot looks for the networks it knows after a minute and then every five
  minutes, and goes back to one by itself. The hotspot may drop for some seconds while it looks.
  If a network it can see refuses it (a changed password), it tries less and less, at most every
  half hour.
- While a phone or computer is on the hotspot, it stays.
- A hotspot somebody asked for (in the app, or over Bluetooth) stays until the robot has been on
  Wi-Fi again or restarts.

### The log over Bluetooth needs the PIN
Pollen's Bluetooth service gives the robot's live log to any device in range. Here the device has
to enter the PIN first, as for the other commands, and other devices can't read along.

### Start-up volume

At start-up the speaker is set to the start-up volume, 75% unless changed:
`GET`/`POST /api/volume/startup`, saved on the robot.

### Fixes

- An app started from the data channel or at start-up and stopped from the web API no
  longer fails with "attached to a different loop" (HTTP 400).
- The command link notices when the relay stops answering and connects again.
- A smaller push of an antenna is enough to start the startup app or stop an alarm.

### Local mode for the JavaScript SDK

Pass a `ws://` signaling URL and the SDK connects **straight to the robot's own
signalling server** (port 8443) instead of the hosted relay — no Hugging Face
login, no token, no internet, no public STUN:

```js
import { ReachyMini, localSignalingUrl } from '@pollen-robotics/reachy-mini-sdk';

const robot = new ReachyMini({ signalingUrl: localSignalingUrl('192.168.1.50') });
robot.attachVideo(document.querySelector('video'));
await robot.autoConnect();          // no authenticate()/login() needed
robot.setHeadRpyDeg(0, 10, -20);
```

Everything after the connection is unchanged: camera and microphone tracks,
two-way audio, motion commands, state streaming and the JSON-RPC data channel.

`ts/examples/local-test/` is a single-file test page (camera view + sliders):
build it with `node examples/local-test/build.mjs` from `ts/` and open
`ts/examples/local-test/dist/reachy-mini-local-test.html` in a browser.

### Headless simulator streams its camera

`reachy-mini-daemon --sim --headless` now renders the simulated camera
offscreen, so the WebRTC stream works in Docker/CI (upstream only streamed it
when the MuJoCo window was open).

## Notes

- The Hugging Face login/OAuth code is still in the SDK for upstream
  compatibility; local mode never calls it.
- `/docs` (FastAPI's Swagger UI) loads its JavaScript from a CDN when opened in a
  browser; the API itself does not need it.
