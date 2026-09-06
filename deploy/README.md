# Deployment

See `docs/12-packaging-deployment.md` for the full spec. This directory holds
the artifacts it calls for; **none of them have been run against real
hardware** (no Raspberry Pi, no multi-arch Docker build environment was
available while building this — see `PROGRESS.md`). Treat everything here as
written-from-spec, not verified.

## Files

| File | Purpose |
|---|---|
| `install.sh` | One-command install on Raspberry Pi OS Lite: apt deps, venv, systemd unit, config scaffold. Idempotent — safe to re-run. |
| `openrestore.service` | The systemd unit `install.sh` installs. `Type=notify` + `WatchdogSec=30` — the daemon calls `sd_notify` itself (`core/systemd_notify.py`), so a wedged event loop gets restarted, not just a crashed process. |
| `Dockerfile` | Multi-arch (arm64/armv7/amd64) image. Build with `docker buildx build --platform linux/amd64,linux/arm64,linux/arm/v7`. **Run with `--net=host`** — LIFX/WiZ discovery is a UDP broadcast a bridged network can't see. |

## Quick start (Pi)

```
curl -sSL https://.../install.sh | sudo bash
```

Then browse to `http://<hostname>.local:8080`.

## Quick start (Docker / NAS / x86)

```
docker build -f deploy/Dockerfile -t openrestore .
docker run --net=host \
  -v openrestore-data:/var/lib/openrestore \
  -v /path/to/config.yaml:/etc/openrestore/config.yaml:ro \
  openrestore
```

## Read-only root (manual — not scripted)

The leading cause of death for always-on Pis is SD corruption from unclean
power loss. `install.sh` deliberately does **not** flip this on automatically
— toggling overlay filesystems unattended, on hardware nobody tested this
against, risks leaving a device that won't boot. Do it by hand once the
daemon is confirmed working:

```
sudo raspi-config nonint enable_overlayfs   # or: raspi-config -> Performance -> Overlay FS
```

`/var/lib/openrestore` should remain a separate, real (non-overlay) ext4
partition — `install.sh` already points `paths.data` there via
`config.yaml`, so nothing else needs to change once overlay is on.

**Before editing anything on a read-only root** (config, routines, curves):

```
sudo mount -o remount,rw /            # make writable
# ...edit...
sudo mount -o remount,ro /            # make read-only again
```

(A pair of `deploy/make-writable.sh` / `deploy/make-readonly.sh` wrapper
scripts would be a nice follow-up — not written here since there was no Pi
to confirm the exact overlay-remount incantation on.)

## Updates and rollback

`openrestore update` (spec 12: git-fetch a tagged release, install into a new
venv directory, symlink swap, retain the previous venv for one rollback) is
**not built yet**. Re-running `install.sh` is the current update path — it
reinstalls into the same venv in place rather than symlink-swapping, so
there's no rollback if a new version is bad. Flagging this as the biggest
gap versus the spec's acceptance criteria ("Update and rollback both
verified").

## Portability matrix

See `docs/12-packaging-deployment.md` "Portability matrix" — this project's
own CI runs the mock-driver path (macOS/Linux dev, x86) via `pytest`; the
Pi-hardware and Docker rows are unverified for the reason at the top of this
file.
