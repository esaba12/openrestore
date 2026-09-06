# OpenRestore

A bedside sleep clock built from a smart bulb in a lamp you already own and a speaker you already own. Sunrise alarm, wind-down routines, sound machine. Self-hosted, LAN-only, no cloud, no subscription.

Replaces a $170 Hatch Restore plus a $60/year content subscription for about $65 in parts.

**Status:** all ten build tasks are code-complete and pass `pytest`/`ruff`/`mypy --strict` against mock drivers (`openrestore serve --mock-light --mock-audio`). The two hardware-dependent tasks (09: LIFX driver, 10: packaging & deploy) still need a real bulb and a real Pi to close out their acceptance criteria — see `PROGRESS.md` for exactly what's verified versus still outstanding.

## Where to look

- **Building it?** Read `START-HERE.md`.
- **Where things stand right now?** `PROGRESS.md` — task-by-task status, what's hardware-blocked, and every non-obvious judgment call made along the way.
- **What it is?** `docs/00-overview.md` indexes all 16 specs.
- **Curious about the light?** Open `tools/sunrise-visualizer.html` in a browser. No hardware needed.
- **What to buy?** `docs/13-bom.md`.
- **Deploying it?** `deploy/README.md` (`install.sh`, the systemd unit, Docker) — written from spec, not yet run against real hardware.
- **Bulb compatibility?** `hardware/bulb-compatibility.md` — a template pending a real LIFX unit to measure.

## Running it locally

```
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/openrestore serve --mock-light --mock-audio
```

Browse to `http://localhost:8080`. A real LIFX bulb: add `--lifx-mac <mac>` (or `--lifx-ip` to skip discovery) in place of `--mock-light`. A `config.yaml` (`--config path/to/config.yaml`, schema in `docs/11-config-and-onboarding.md`) can set all of this instead of flags.
