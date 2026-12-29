# Keeping the fork up to date with Pollen

This fork follows [pollen-robotics/reachy_mini](https://github.com/pollen-robotics/reachy_mini)
by itself. Everything for that lives in this `fork/` folder and in three
workflows, so Pollen's files stay untouched and updates merge cleanly.

| workflow | when | what you do |
|---|---|---|
| **Sync with Pollen** (`upstream-sync.yml`) | Mondays, or *Run workflow* | A pull request *Update from Pollen* appears. Checks green: click **Merge**. |
| **Follow Pollen's releases** (`pollen-release.yml`) | daily, or *Run workflow* | Nothing. When Pollen releases `vX.Y.Z`, the fork publishes `vX.Y.Z-local` once every check passes, and tells Studio. |
| **Fork checks** (`fork-checks.yml`) | every pull request, push and fork release | Nothing, unless one goes red. |

When something can't be done automatically (Pollen changed the same lines as
the fork), nothing is pushed or published, and the run's page (*Actions*) lists
the files and Pollen's commits involved. For the weekly sync that is only a
note: the code isn't released yet. For a release the run fails and GitHub sends
an email: that's the moment for a session with Claude.

## What the checks guard

- **Outside addresses** (`ci/outside_addresses.py`): every internet address in
  the daemon and SDK code must be listed in `ci/outside_addresses.txt` with the
  reason it's harmless. If Pollen adds code that talks to a new server, the
  check fails and names the file and line.
- **Simulated robot** (`ci/daemon_check.py`): starts the daemon in mockup
  simulation with an access token and checks the token (the robot itself gets
  in without it, other machines need it, also on the WebRTC port), a move, and
  the idle behaviours.
- **Phone-home guard** (same script): records every network call the daemon
  makes for 90 seconds (Pollen's telemetry sends every 60 s) with `strace`. In
  offline mode only local traffic is allowed: the robot's own ports and mDNS
  discovery. A DNS lookup, an internet address or a proxy fails the check.
  `--online` turns offline mode off to prove the guard notices (it catches
  Pollen's telemetry to `eu.i.posthog.com`).
- **Unit tests**: Pollen's suite and the fork's, on pushes and releases (on
  pull requests Pollen's own `pytest.yml` runs them).

Run them on your own computer (Linux; `sudo apt install strace`):

```
uv sync --group dev
uv run python fork/ci/outside_addresses.py
uv run python fork/ci/daemon_check.py            # about 2 minutes
```

## Releases

Pollen makes releases on separate branches (`v1.16-release`), not on `main`.
So the fork's `main` follows Pollen's `main` (their work in progress, for
development), and each fork release is built from Pollen's **release** plus
the fork's own changes: `v1.16.0-local` is Pollen's `v1.16.0` with this fork's
changes. When the fork gains a feature between Pollen releases, the next one is
`v1.16.0-local.2`, and so on. The package version stays Pollen's (`1.16.0`).

Studio installs the `-local` release it was built and tested with
(`reachy_studio/fork_version.py`); *Follow the fork* opens a Studio pull request
for each new one.

## One-time setup

GitHub's built-in Actions token may not push Pollen's workflow changes, and
the pull requests it opens don't start the checks. So the workflows use a
token of yours, stored as the secret `SYNC_TOKEN`:

1. GitHub → your picture → **Settings** → **Developer settings** →
   **Personal access tokens** → **Fine-grained tokens** → **Generate new token**.
2. Name: `Reachy fork sync`. Expiration: the longest offered (put a reminder
   in your calendar to renew it).
3. **Repository access** → *Only select repositories* → `reachy_mini` and
   `Reachy_Mini_Local_Studio`.
4. **Permissions** → Repository permissions, set to *Read and write*:
   **Contents**, **Pull requests**, **Issues**, **Workflows**.
5. **Generate token** and copy it.
6. In **both** repositories: **Settings** → **Secrets and variables** →
   **Actions** → **New repository secret** → name `SYNC_TOKEN`, paste.

Optional, to stop red crosses from Pollen's own publishing workflows (they
publish Pollen's npm package and docs, so they always fail in a fork): in
**Actions**, open each of *Publish npm*, *Build HF documentation* and *Allure
Report* → **⋯** → **Disable workflow**.
