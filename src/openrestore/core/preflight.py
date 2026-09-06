"""Preflight: the T-5min checks docs/10-reliability.md owns, and the pure
function that turns their results into a fallback tier for the routine
engine to arm *before* the alarm fires, not at it.

Kept deliberately separate from `core/scheduler.py` (which only knows
`Store`/`Clock`/`EventBus`, no drivers) and from `core/routines.py` (which
executes a tier, but shouldn't decide one) — `app.py`'s event-bus
subscriber is what actually has every driver in hand, so it's the one that
runs `run_preflight_checks()` when `EventType.PREFLIGHT_DUE` fires."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from openrestore.drivers.audio.base import AudioOutput
from openrestore.drivers.buzzer.base import Buzzer
from openrestore.drivers.light.base import Light

# docs/10-reliability.md's `/api/health` example: "storage": {"free_mb": 1840}
# — no threshold is specified there or in docs/12; 100MB is a conservative
# floor (SQLite WAL + a day of journald-on-disk logs is nowhere near this),
# picked here rather than left unenforced. Flagging as a spec gap.
_MIN_FREE_MB = 100.0

FallbackTier = str  # "full" | "audio_only" | "buzzer" | "failed"

FULL: FallbackTier = "full"
AUDIO_ONLY: FallbackTier = "audio_only"
BUZZER: FallbackTier = "buzzer"
FAILED: FallbackTier = "failed"

_TIER_RANK = {FULL: 0, AUDIO_ONLY: 1, BUZZER: 2, FAILED: 3}


def worse_tier(a: FallbackTier, b: FallbackTier) -> FallbackTier:
    """The more-degraded of two tiers — used to make live degradation
    one-directional within a run (docs/10-reliability.md "Degrade, never
    fail silently"): once a device has failed, don't flap back to trusting
    it again mid-routine just because one later call happened to succeed."""
    return a if _TIER_RANK[a] >= _TIER_RANK[b] else b


@dataclass(frozen=True, slots=True)
class PreflightResult:
    clock_ok: bool
    light_ok: bool
    audio_ok: bool
    buzzer_ok: bool
    disk_ok: bool
    free_mb: float | None
    tier: FallbackTier
    reasons: tuple[str, ...]

    @property
    def degraded(self) -> bool:
        return self.tier != FULL or not self.disk_ok or not self.clock_ok


def determine_fallback_tier(*, light_ok: bool, audio_ok: bool, buzzer_ok: bool) -> FallbackTier:
    """docs/10-reliability.md's chain: `light + audio -> audio only ->
    buzzer -> logged failure`. Pure function — the actual checks that
    produce `light_ok`/`audio_ok`/`buzzer_ok` need real drivers and belong
    in `run_preflight_checks()`, but the decision itself doesn't, and is
    easiest to get right (and test exhaustively) in isolation."""
    if light_ok and audio_ok:
        return FULL
    if audio_ok:
        return AUDIO_ONLY
    if buzzer_ok:
        return BUZZER
    return FAILED


async def run_preflight_checks(
    *,
    light: Light,
    audio: AudioOutput,
    buzzer: Buzzer,
    clock_synced: bool,
    data_dir: Path,
) -> PreflightResult:
    """docs/10-reliability.md "Preflight (T-5 minutes)": clock sane, light
    round-trip, audio openable + inaudible test tone, buzzer GPIO readable,
    free disk space. Never raises — a failing check is data, not an
    exception; that's the whole point of a preflight."""
    reasons: list[str] = []

    light_ok = await light.is_reachable()
    if not light_ok:
        reasons.append("light unreachable")

    audio_ok = await audio.is_available()
    if audio_ok:
        try:
            await audio.test_tone()
        except Exception:
            audio_ok = False
    if not audio_ok:
        reasons.append("audio device not openable")

    buzzer_ok = await buzzer.is_reachable()
    if not buzzer_ok:
        reasons.append("fallback buzzer not reachable")

    free_mb: float | None = None
    disk_ok = True
    try:
        free_mb = shutil.disk_usage(data_dir).free / (1024 * 1024)
        disk_ok = free_mb >= _MIN_FREE_MB
    except OSError:
        disk_ok = False
    if not disk_ok:
        reasons.append("low disk space")

    if not clock_synced:
        reasons.append("clock not synced")

    tier = determine_fallback_tier(light_ok=light_ok, audio_ok=audio_ok, buzzer_ok=buzzer_ok)
    return PreflightResult(
        clock_ok=clock_synced,
        light_ok=light_ok,
        audio_ok=audio_ok,
        buzzer_ok=buzzer_ok,
        disk_ok=disk_ok,
        free_mb=free_mb,
        tier=tier,
        reasons=tuple(reasons),
    )
