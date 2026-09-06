"""docs/10-reliability.md `/api/health` — "the endpoint preflight hits and
the thing that tells a user something is broken before it matters." Kept
decoupled from `app.py` (plain driver instances and values in, a plain
dict out) to match `core/preflight.py`'s layering — no `AppContext` import
here, so this stays testable and reusable without the whole app assembly.
"""

from __future__ import annotations

import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from openrestore.drivers.audio.base import AudioOutput
from openrestore.drivers.buzzer.base import Buzzer
from openrestore.drivers.light.base import Light

# Same floor as core/preflight.py — no threshold is specified in docs/10/12;
# kept identical rather than picking a second number out of the air.
_MIN_FREE_MB = 100.0


def _power_check() -> dict[str, Any]:
    """`vcgencmd get_throttled` is Pi-only — every other host (every dev
    laptop, x86 Docker, a NAS) doesn't have the binary at all. Reported as
    "not applicable" (`ok: None`), not a false "ok" or a failed health
    check over a Pi-specific diagnostic that doesn't apply here."""
    try:
        result = subprocess.run(
            ["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=2.0
        )
    except (OSError, subprocess.SubprocessError):
        return {"ok": None, "throttled": None}
    if result.returncode != 0:
        return {"ok": None, "throttled": None}
    value = result.stdout.strip().removeprefix("throttled=")
    return {"ok": value == "0x0", "throttled": value}


async def build_health(
    *,
    light: Light,
    audio: AudioOutput,
    buzzer: Buzzer,
    clock_synced: bool,
    clock_source: str,
    data_dir: Path,
    next_alarm: datetime | None,
) -> dict[str, Any]:
    """Every check here is a real round-trip (`is_reachable()`,
    `is_available()`), not a cached flag — the same rule docs/10's preflight
    section states explicitly for the light check, applied uniformly."""
    light_ok = await light.is_reachable()
    audio_ok = await audio.is_available()
    buzzer_ok = await buzzer.is_reachable()

    free_mb: float | None = None
    disk_ok = True
    try:
        free_mb = shutil.disk_usage(data_dir).free / (1024 * 1024)
        disk_ok = free_mb >= _MIN_FREE_MB
    except OSError:
        disk_ok = False

    checks: dict[str, Any] = {
        "clock": {"ok": clock_synced, "source": clock_source if clock_synced else None},
        "light": {"ok": light_ok, "id": light.id},
        "audio": {"ok": audio_ok, "output": audio.id, "opened": audio_ok},
        "buzzer": {"ok": buzzer_ok, "id": buzzer.id},
        "storage": {
            "ok": disk_ok,
            "free_mb": round(free_mb, 1) if free_mb is not None else None,
        },
        "power": _power_check(),
        # spec 09's physical puck doesn't exist yet (docs/14-roadmap.md v2) —
        # `None` signals "not configured", distinct from a real failed check.
        "puck": {"ok": None, "last_seen_s": None},
    }

    if not clock_synced:
        status = "unsafe"
    elif not (light_ok and audio_ok and buzzer_ok and disk_ok):
        status = "degraded"
    else:
        status = "ok"

    return {
        "status": status,
        "checks": checks,
        "next_alarm": next_alarm.isoformat() if next_alarm is not None else None,
    }
