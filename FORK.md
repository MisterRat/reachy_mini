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
| Hugging Face central signaling relay (when an HF token is saved) | Not started — local WebRTC on port 8443 still works |
| TURN credentials fetched from a hosted service | Not fetched |
| WebRTC uses Google's public STUN server | No STUN server (LAN host candidates only) |
| Recorded-move datasets downloaded/refreshed from Hugging Face every 24 h | Not downloaded; the local cache is used (`HF_HUB_OFFLINE=1`) |
| App store listing and app-update checks against Hugging Face | Return nothing |
| Daemon self-update from PyPI / GitHub | Refused (HTTP 403) |
| `GET /` loads images from hosted Spaces | Plain local page |

Set `REACHY_MINI_OFFLINE=0` to get the upstream behaviour back.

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
