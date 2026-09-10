# OpenRestore

A bedside sleep clock built from a smart bulb in a lamp you already own and a speaker you
already own. Sunrise alarm, wind-down routines, sound machine. Self-hosted, LAN-only, no
cloud, no subscription.

**Replaces a $170 Hatch Restore plus a $60/year content subscription for about $65 in parts.**

[![CI](https://github.com/esaba12/openrestore/actions/workflows/ci.yml/badge.svg)](https://github.com/esaba12/openrestore/actions/workflows/ci.yml)

![Sunrise curve](docs/media/sunrise-visualizer.png)

*The sunrise curve, rendered by `tools/sunrise-visualizer.html` — open it in a browser to
scrub through any curve. No hardware needed.*

## What it does

- **Sunrise alarm** — drives brightness and color temperature along a configurable curve
  over a wake window, so the light ramps instead of snapping on.
- **Wind-down routines** — declarative YAML (`routines/winddown.yaml`) for the reverse:
  dimming and warming toward sleep.
- **Sound machine** — a local sound library with its own manifest and credits, played
  through `mpv`.
- **Runs entirely on your LAN** — REST, WebSocket, and MQTT interfaces, plus a web UI.
  Nothing phones home, and there's no account to make.
- **Survives the things that actually break an alarm** — DST transitions, restarts,
  an unreachable bulb, and a dead network all have defined behavior.

## Architecture

Three layers, with hardware access behind a driver interface. That's what lets the whole
system run — and be tested — with no bulb, no speaker, and no Pi.

```mermaid
flowchart TD
    subgraph clients [" "]
        WEB["Web UI / PWA<br/><code>web/</code>"]
        MQ["MQTT client"]
    end

    subgraph api ["api/ — transport"]
        REST["rest.py"]
        WS["ws.py"]
        MQTT["mqtt.py"]
        AUTH["auth.py"]
    end

    subgraph core ["core/ — logic, no I/O"]
        SCHED["scheduler.py<br/><i>recurrence, DST, drift</i>"]
        SUN["sunrise.py + curves.py<br/><i>pure interpolation</i>"]
        STATE["state.py<br/><i>authoritative state</i>"]
        PRE["preflight.py + health.py<br/><i>T-5min checks</i>"]
        STORE[("store.py<br/>SQLite WAL")]
    end

    subgraph drivers ["drivers/ — base + mock + real"]
        LIGHT["light/ → lifx | mock"]
        AUDIO["audio/ → mpv | mock"]
        BUZZ["buzzer/ → gpio | mock"]
        INPUT["input/ → mock"]
    end

    WEB --> REST & WS
    MQ --> MQTT
    REST & WS & MQTT --> AUTH --> STATE
    SCHED --> SUN --> LIGHT
    SCHED --> AUDIO & BUZZ
    STATE <--> STORE
    PRE --> LIGHT & AUDIO
    INPUT --> STATE
```

## Run it locally

No hardware required — the mock drivers implement the same interfaces as the real ones.

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/openrestore serve --mock-light --mock-audio
```

Browse to `http://localhost:8080`.

With a real LIFX bulb, swap `--mock-light` for `--lifx-mac <mac>` (or `--lifx-ip` to skip
discovery). A `config.yaml` can set all of this instead of flags — pass `--config
path/to/config.yaml`; the schema is in `docs/11-config-and-onboarding.md`.

```bash
make check      # ruff + mypy + pytest, the same three CI runs
```

## Notable decisions

**Every driver is an interface with a mock beside it.** `drivers/light/base.py` defines
the contract; `lifx.py` and `mock.py` both implement it. This isn't ceremony — it's the
only reason a project about a physical lamp has 27 test files and a CI pipeline that runs
on a machine with no lamp attached.

**Driver conformance is its own test suite.** `tests/conformance/light.py` runs the same
assertions against *any* light implementation, so a second bulb vendor has a pass/fail bar
to meet rather than a vague "should behave like LIFX."

**Wall clock is truth — nothing sleeps until an event.** Every timed component recomputes
its position from `datetime.now(tz)` on each tick and at startup, which makes restarts,
clock steps, and DST transitions non-events rather than special cases. Restart at minute 17
of a 30-minute sunrise and it resumes at minute 17. Every timed component takes a `Clock`
dependency, so tests inject a fake one and never call `sleep()`.

**It refuses to fire on a clock it doesn't trust.** If neither NTP nor an RTC has supplied
a time this boot, the daemon reports degraded health and declines to fire rather than
guessing — a 3am alarm is worse than a missed one.

**Failure has a defined path, not a stack trace.** `preflight.py` runs checks five minutes
before an alarm fires, and `test_fallback.py` covers what happens when the bulb is
unreachable at T-0 — the buzzer still goes off. An alarm that silently doesn't fire is
worse than a loud one.

**Core is pure; I/O lives at the edges.** `curves.py` is pure interpolation, `sunrise.py`
turns a curve into `Light.apply()` calls, and neither touches a socket. State persists to
SQLite in WAL mode so a mid-write power cut doesn't corrupt the alarm table. No vendor
concept — no `hsbk`, no `mirek`, no `dimming` — is allowed above the driver layer.

**The deployment target picked the dependencies.** It runs on a Raspberry Pi Zero 2 W with
no compiler, so nothing ships without a prebuilt arm64 wheel, and GPIO/I²C/ALSA imports
happen lazily inside their adapters rather than at module scope. That's the difference
between a daemon that starts on any host and one that only starts on the author's.

## Status

All ten build tasks are code-complete and pass `pytest` / `ruff` / `mypy --strict` against
the mock drivers. **The two hardware-dependent tasks are not yet verified on real
hardware:** task 09 (LIFX driver) needs a physical bulb, and task 10 (packaging & deploy)
needs a real Pi. `deploy/` — `install.sh`, the systemd unit, the Dockerfile — is written
from spec and has not been run end-to-end.

`PROGRESS.md` has the task-by-task breakdown: what's verified, what's hardware-blocked, and
the non-obvious judgment calls made along the way.

## Where to look

| Question | File |
|---|---|
| How do I build one? | `START-HERE.md` |
| What's actually done? | `PROGRESS.md` |
| How does it work? | `docs/00-overview.md` (indexes all 16 specs) |
| What do I buy? | `docs/13-bom.md` |
| How do I deploy it? | `deploy/README.md` |
| Will my bulb work? | `hardware/bulb-compatibility.md` |
