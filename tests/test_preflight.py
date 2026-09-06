from __future__ import annotations

from pathlib import Path

from openrestore.core.clock import FakeClock
from openrestore.core.preflight import (
    AUDIO_ONLY,
    BUZZER,
    FAILED,
    FULL,
    determine_fallback_tier,
    run_preflight_checks,
)
from openrestore.drivers.audio.mock import MockAudioOutput
from openrestore.drivers.buzzer.mock import MockBuzzer
from openrestore.drivers.light.mock import MockLight


def test_tier_is_full_when_light_and_audio_ok() -> None:
    assert determine_fallback_tier(light_ok=True, audio_ok=True, buzzer_ok=True) == FULL
    assert determine_fallback_tier(light_ok=True, audio_ok=True, buzzer_ok=False) == FULL


def test_tier_is_audio_only_when_only_light_fails() -> None:
    assert determine_fallback_tier(light_ok=False, audio_ok=True, buzzer_ok=True) == AUDIO_ONLY
    assert determine_fallback_tier(light_ok=False, audio_ok=True, buzzer_ok=False) == AUDIO_ONLY


def test_tier_is_buzzer_when_audio_fails_but_buzzer_ok() -> None:
    assert determine_fallback_tier(light_ok=True, audio_ok=False, buzzer_ok=True) == BUZZER
    assert determine_fallback_tier(light_ok=False, audio_ok=False, buzzer_ok=True) == BUZZER


def test_tier_is_failed_when_audio_and_buzzer_both_fail() -> None:
    assert determine_fallback_tier(light_ok=True, audio_ok=False, buzzer_ok=False) == FAILED
    assert determine_fallback_tier(light_ok=False, audio_ok=False, buzzer_ok=False) == FAILED


async def test_run_preflight_checks_all_healthy(fake_clock: FakeClock, tmp_path: Path) -> None:
    light = MockLight(fake_clock)
    audio = MockAudioOutput(fake_clock)
    buzzer = MockBuzzer(fake_clock)

    result = await run_preflight_checks(
        light=light, audio=audio, buzzer=buzzer, clock_synced=True, data_dir=tmp_path
    )

    assert result.tier == FULL
    assert result.light_ok and result.audio_ok and result.buzzer_ok and result.disk_ok
    assert result.clock_ok is True
    assert result.reasons == ()
    assert result.degraded is False


async def test_run_preflight_checks_degrades_when_light_unreachable(
    fake_clock: FakeClock, tmp_path: Path
) -> None:
    light = MockLight(fake_clock, reachable=False)
    audio = MockAudioOutput(fake_clock)
    buzzer = MockBuzzer(fake_clock)

    result = await run_preflight_checks(
        light=light, audio=audio, buzzer=buzzer, clock_synced=True, data_dir=tmp_path
    )

    assert result.tier == AUDIO_ONLY
    assert result.light_ok is False
    assert "light unreachable" in result.reasons
    assert result.degraded is True


async def test_run_preflight_checks_reports_unsynced_clock_without_forcing_a_tier_change(
    fake_clock: FakeClock, tmp_path: Path
) -> None:
    """An unsynced clock is its own, separately-handled failure mode
    (`Scheduler` already refuses to fire at all — docs/00-overview.md rule
    6); preflight just surfaces it in the report rather than downgrading
    the light/audio-driven fallback tier for it."""
    light = MockLight(fake_clock)
    audio = MockAudioOutput(fake_clock)
    buzzer = MockBuzzer(fake_clock)

    result = await run_preflight_checks(
        light=light, audio=audio, buzzer=buzzer, clock_synced=False, data_dir=tmp_path
    )

    assert result.tier == FULL
    assert result.clock_ok is False
    assert "clock not synced" in result.reasons
    assert result.degraded is True


async def test_run_preflight_checks_reports_missing_data_dir_as_low_disk(
    fake_clock: FakeClock, tmp_path: Path
) -> None:
    light = MockLight(fake_clock)
    audio = MockAudioOutput(fake_clock)
    buzzer = MockBuzzer(fake_clock)
    missing = tmp_path / "does-not-exist"

    result = await run_preflight_checks(
        light=light, audio=audio, buzzer=buzzer, clock_synced=True, data_dir=missing
    )

    assert result.disk_ok is False
    assert result.free_mb is None
    assert "low disk space" in result.reasons
