"""`MockBuzzer` and `GpioBuzzer` — the last-resort fallback device in
docs/10-reliability.md's failure chain. No real GPIO hardware is available
(see PROGRESS.md), so `GpioBuzzer` is tested against a fake device
stand-in that records on()/off() calls, driven by a `FakeClock` the same
way `tests/test_sunrise.py` drives `run_ramp`."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Coroutine
from typing import Any

import pytest

from openrestore.core.clock import FakeClock
from openrestore.core.errors import DeviceUnreachable
from openrestore.drivers.buzzer.gpio import GpioBuzzer
from openrestore.drivers.buzzer.mock import MockBuzzer


async def _drive(fake_clock: FakeClock, coro: Coroutine[Any, Any, None], step_s: float) -> None:
    task = asyncio.ensure_future(coro)
    for _ in range(2000):
        await asyncio.sleep(0)
        if task.done():
            break
        fake_clock.advance(step_s)
    else:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        raise AssertionError("buzzer loop did not finish driving in time")
    await task


class _FakeGpioDevice:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def on(self) -> None:
        self.calls.append("on")

    def off(self) -> None:
        self.calls.append("off")

    def close(self) -> None:
        self.calls.append("close")


# --- MockBuzzer --------------------------------------------------------


async def test_mock_buzzer_fire_and_stop(fake_clock: FakeClock) -> None:
    buzzer = MockBuzzer(fake_clock)
    assert await buzzer.is_reachable() is True

    await buzzer.fire()
    assert buzzer.firing is True

    await buzzer.stop()
    assert buzzer.firing is False
    assert [c.action for c in buzzer.history] == ["fire", "stop"]


async def test_mock_buzzer_unreachable_raises_on_fire(fake_clock: FakeClock) -> None:
    buzzer = MockBuzzer(fake_clock, reachable=False)
    with pytest.raises(DeviceUnreachable):
        await buzzer.fire()


# --- GpioBuzzer ----------------------------------------------------------


async def test_gpio_buzzer_beeps_at_the_configured_interval(fake_clock: FakeClock) -> None:
    buzzer = GpioBuzzer(18, fake_clock, beep_interval_s=1.0)
    device = _FakeGpioDevice()
    buzzer._ensure_device = lambda: device  # type: ignore[method-assign]

    # `fire()` only starts the beep loop as a background task and returns
    # immediately (mirrors `AudioOutput.play()`'s fire-and-forget contract),
    # so it's `buzzer._task` that needs driving against the fake clock, not
    # `fire()` itself.
    await buzzer.fire(duration_s=4.0)
    assert buzzer._task is not None  # noqa: SLF001
    await _drive(fake_clock, buzzer._task, step_s=1.0)  # noqa: SLF001

    # 4s at a 1s on / 1s off cadence: on,off,on,off (2 full cycles).
    assert device.calls.count("on") == 2
    assert device.calls.count("off") >= 2
    assert device.calls[-1] == "off"  # always leaves the pin off


async def test_gpio_buzzer_stop_cancels_an_in_progress_fire(fake_clock: FakeClock) -> None:
    buzzer = GpioBuzzer(18, fake_clock, beep_interval_s=1.0)
    device = _FakeGpioDevice()
    buzzer._ensure_device = lambda: device  # type: ignore[method-assign]

    await buzzer.fire(duration_s=60.0)
    await asyncio.sleep(0)  # let the beep loop's first `device.on()` land
    await buzzer.stop()

    assert device.calls[-1] == "off"
    assert buzzer._task is None  # noqa: SLF001


async def test_gpio_buzzer_is_reachable_false_when_gpiozero_unavailable(
    fake_clock: FakeClock,
) -> None:
    # No real GPIO/gpiozero pin factory exists in this environment (or most
    # dev laptops) — `_ensure_device` raising is exactly what "unreachable"
    # looks like, unmocked.
    buzzer = GpioBuzzer(18, fake_clock)
    assert await buzzer.is_reachable() is False


async def test_gpio_buzzer_fire_raises_device_unreachable_when_pin_unusable(
    fake_clock: FakeClock,
) -> None:
    buzzer = GpioBuzzer(18, fake_clock)

    def _boom() -> Any:
        raise RuntimeError("no pin factory")

    buzzer._ensure_device = _boom  # type: ignore[method-assign]
    with pytest.raises(DeviceUnreachable):
        await buzzer.fire()
