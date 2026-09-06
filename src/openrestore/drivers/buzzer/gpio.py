"""`GpioBuzzer`: a $1 piezo buzzer on a GPIO pin, driven via `gpiozero`
(pure Python, no compiler needed — satisfies docs/00-overview.md's
no-C-extension constraint). `gpiozero` is imported lazily inside the
constructor, never at module scope, per docs/00-overview.md rule 3 ("the
daemon must start on any host") — importing this module must never require
GPIO hardware or `gpiozero`'s pin-factory autodetection to succeed.

Untested against real hardware: no Raspberry Pi/GPIO was available while
building this (see PROGRESS.md). `tests/test_buzzer_gpio.py` verifies the
beep-pattern timing and cleanup logic against a fake `DigitalOutputDevice`
stand-in, not a real `gpiozero.Buzzer`.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import structlog

from openrestore.core.clock import Clock
from openrestore.core.errors import DeviceUnreachable

logger = structlog.get_logger()

# A plain on/off piezo (not a tonal one) just needs GPIO toggled to produce
# an audible beep-beep-beep rather than a continuous tone — more
# alarm-clock-like, and distinguishable from a stuck-on fault.
_BEEP_INTERVAL_S = 0.25


class GpioBuzzer:
    def __init__(
        self,
        pin: int,
        clock: Clock,
        id: str = "gpio-buzzer",
        *,
        beep_interval_s: float = _BEEP_INTERVAL_S,
    ) -> None:
        self.id = id
        self._pin = pin
        self._clock = clock
        self._beep_interval_s = beep_interval_s
        self._device: Any | None = None
        self._task: asyncio.Task[None] | None = None

    def _ensure_device(self) -> Any:
        if self._device is None:
            import gpiozero  # type: ignore[import-untyped]  # lazy: docs/00-overview.md rule 3

            self._device = gpiozero.Buzzer(self._pin)
        return self._device

    async def fire(self, *, duration_s: float = 60.0) -> None:
        try:
            device = self._ensure_device()
        except Exception as exc:
            raise DeviceUnreachable(f"{self.id} (pin {self._pin}) unavailable: {exc}") from exc
        await self.stop()  # idempotent restart: cancel any prior beep loop first
        self._task = asyncio.ensure_future(self._beep_loop(device, duration_s))

    async def _beep_loop(self, device: Any, duration_s: float) -> None:
        elapsed = 0.0
        try:
            while elapsed < duration_s:
                device.on()
                await self._clock.sleep(self._beep_interval_s)
                device.off()
                await self._clock.sleep(self._beep_interval_s)
                elapsed += 2 * self._beep_interval_s
        finally:
            device.off()

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._device is not None:
            self._device.off()

    async def is_reachable(self) -> bool:
        try:
            self._ensure_device()
            return True
        except Exception:
            logger.warning("buzzer.gpio_unavailable", pin=self._pin)
            return False

    async def close(self) -> None:
        await self.stop()
        if self._device is not None:
            self._device.close()
            self._device = None
