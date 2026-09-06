"""The docs/10-reliability.md fallback chain wired into `RoutineEngine`:
`light + audio -> audio only -> buzzer -> logged failure`, downgrade-only,
plus preflight priming and the `path_used` audit trail. See
`core/preflight.py` and `core/routines.py`'s "fallback chain" section."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from openrestore.core.clock import FakeClock
from openrestore.core.events import Event, EventBus, EventType, Handler
from openrestore.core.preflight import AUDIO_ONLY, BUZZER, FAILED, FULL
from openrestore.core.routines import RoutineEngine, RoutineState, load_routine
from openrestore.core.store import Store
from openrestore.drivers.audio.mock import MockAudioOutput
from openrestore.drivers.buzzer.mock import MockBuzzer
from openrestore.drivers.light.mock import MockLight

REPO_ROOT = Path(__file__).resolve().parent.parent
ROUTINES_DIR = REPO_ROOT / "routines"
CURVES_DIR = REPO_ROOT / "curves"


def _events_collector(events: list[Event]) -> Handler:
    async def _collect(event: Event) -> None:
        events.append(event)

    return _collect


async def _engine(
    clock: FakeClock,
    *,
    light_reachable: bool = True,
    audio_available: bool = True,
    buzzer_reachable: bool = True,
    store: Store | None = None,
) -> tuple[RoutineEngine, MockLight, MockAudioOutput, MockBuzzer, list[Event]]:
    light = MockLight(clock, reachable=light_reachable)
    audio = MockAudioOutput(clock, available=audio_available)
    buzzer = MockBuzzer(clock, reachable=buzzer_reachable)
    bus = EventBus()
    events: list[Event] = []
    bus.subscribe(_events_collector(events))
    engine = RoutineEngine(
        light, audio, clock, bus, curves_dir=CURVES_DIR, buzzer=buzzer, store=store
    )
    return engine, light, audio, buzzer, events


def _weekday_wake():
    return load_routine(ROUTINES_DIR / "weekday-wake.yaml")


def _unreachable_events(events: list[Event]) -> list[Event]:
    return [e for e in events if e.type == EventType.DEVICE_UNREACHABLE]


async def test_light_failure_downgrades_to_audio_only_and_audio_still_plays(
    fake_clock: FakeClock,
) -> None:
    engine, _light, audio, _buzzer, events = await _engine(fake_clock, light_reachable=False)
    trigger_at = fake_clock.now() + timedelta(minutes=30)
    run = await engine.start_routine(_weekday_wake(), trigger_at=trigger_at)

    # The very first sunrise tick tries to apply the curve to the (dead) light.
    assert run.fallback_tier == AUDIO_ONLY
    assert [e.payload["device"] for e in _unreachable_events(events)] == ["light"]

    # Advance to the chime step (trigger - 3m) — audio should still work.
    fake_clock.advance((timedelta(minutes=27)).total_seconds())
    await engine.tick()
    assert audio.playing is not None
    assert run.fallback_tier == AUDIO_ONLY  # unchanged — audio succeeded


async def test_audio_failure_downgrades_to_buzzer_and_buzzer_fires_at_alarm(
    fake_clock: FakeClock,
) -> None:
    engine, _light, _audio, buzzer, events = await _engine(fake_clock, audio_available=False)
    trigger_at = fake_clock.now() + timedelta(minutes=30)
    run = await engine.start_routine(_weekday_wake(), trigger_at=trigger_at)

    # Advance to the chime step's first tick (trigger - 3m): audio.play() fails.
    fake_clock.advance(timedelta(minutes=27).total_seconds())
    await engine.tick()
    assert run.fallback_tier == BUZZER
    assert "audio" in [e.payload["device"] for e in _unreachable_events(events)]
    assert buzzer.firing is False  # not yet — buzzer only engages during ALARM

    # Advance into ALARM.
    fake_clock.advance(timedelta(minutes=3).total_seconds())
    await engine.tick()
    assert run.state == RoutineState.ALARM
    assert buzzer.firing is True


async def test_buzzer_also_unreachable_downgrades_to_failed_without_raising(
    fake_clock: FakeClock,
) -> None:
    engine, _light, _audio, _buzzer, events = await _engine(
        fake_clock, audio_available=False, buzzer_reachable=False
    )
    trigger_at = fake_clock.now() + timedelta(minutes=1)
    run = await engine.start_routine(_weekday_wake(), trigger_at=trigger_at)
    fake_clock.advance(60)
    await engine.tick()  # audio fails -> BUZZER, then buzzer.fire() also fails -> FAILED

    assert run.state == RoutineState.ALARM
    assert run.fallback_tier == FAILED
    devices = [e.payload["device"] for e in _unreachable_events(events)]
    assert devices == ["audio", "buzzer"]


async def test_tier_never_upgrades_even_if_the_device_recovers(fake_clock: FakeClock) -> None:
    engine, light, _audio, _buzzer, _events = await _engine(fake_clock, light_reachable=False)
    trigger_at = fake_clock.now() + timedelta(minutes=30)
    run = await engine.start_routine(_weekday_wake(), trigger_at=trigger_at)
    assert run.fallback_tier == AUDIO_ONLY

    light.set_reachable(True)  # the bulb comes back...
    fake_clock.advance(60)
    await engine.tick()
    assert run.fallback_tier == AUDIO_ONLY  # ...but this run doesn't trust it again


async def test_apply_preflight_result_seeds_a_not_yet_started_run(fake_clock: FakeClock) -> None:
    engine, _light, _audio, _buzzer, _events = await _engine(fake_clock)
    engine.apply_preflight_result("a1", "2024-06-03", AUDIO_ONLY)

    trigger_at = fake_clock.now() + timedelta(minutes=1)
    run = await engine.start_routine(
        _weekday_wake(), trigger_at=trigger_at, alarm_id="a1", local_date="2024-06-03"
    )
    assert run.fallback_tier == AUDIO_ONLY


async def test_apply_preflight_result_downgrades_a_live_run_but_never_upgrades(
    fake_clock: FakeClock,
) -> None:
    engine, _light, _audio, _buzzer, _events = await _engine(fake_clock)
    trigger_at = fake_clock.now() + timedelta(minutes=30)
    run = await engine.start_routine(
        _weekday_wake(), trigger_at=trigger_at, alarm_id="a1", local_date="2024-06-03"
    )
    assert run.fallback_tier == FULL

    engine.apply_preflight_result("a1", "2024-06-03", BUZZER)
    assert run.fallback_tier == BUZZER

    engine.apply_preflight_result("a1", "2024-06-03", FULL)  # a later, rosier check
    assert run.fallback_tier == BUZZER  # ignored — never upgrades


async def test_path_used_is_persisted_once_the_occurrence_row_exists(
    fake_clock: FakeClock, tmp_path: Path
) -> None:
    store = await Store.open(tmp_path / "db.sqlite")
    try:
        engine, _light, _audio, _buzzer, _events = await _engine(
            fake_clock, audio_available=False, store=store
        )
        trigger_at = fake_clock.now() + timedelta(minutes=1)
        await engine.start_routine(
            _weekday_wake(), trigger_at=trigger_at, alarm_id="a1", local_date="2024-06-03"
        )

        # Occurrence doesn't exist yet — the scheduler hasn't fired. A tick
        # in ALARM state before that must not crash on the missing row.
        fake_clock.advance(60)
        await engine.tick()
        assert (await store.list_occurrences()) == []

        # Now the scheduler "fires" (as it would independently, via its own
        # tick) and reserves the occurrence...
        await store.reserve_occurrence(
            "a1", "2024-06-03", outcome="fired", fired_at=fake_clock.now().isoformat()
        )
        # ...and the next routine-engine tick self-heals the audit trail.
        fake_clock.advance(5)
        await engine.tick()

        rows = await store.list_occurrences()
        assert len(rows) == 1
        assert rows[0].path_used == BUZZER
    finally:
        await store.close()


async def test_dismiss_stops_a_firing_buzzer(fake_clock: FakeClock) -> None:
    engine, _light, _audio, buzzer, _events = await _engine(fake_clock, audio_available=False)
    trigger_at = fake_clock.now() + timedelta(minutes=1)
    await engine.start_routine(_weekday_wake(), trigger_at=trigger_at)
    fake_clock.advance(60)
    await engine.tick()
    assert buzzer.firing is True

    await engine.dismiss()
    assert buzzer.firing is False
