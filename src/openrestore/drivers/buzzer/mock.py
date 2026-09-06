"""In-memory buzzer for development and tests. Requires no hardware."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from openrestore.core.clock import Clock
from openrestore.core.errors import DeviceUnreachable


@dataclass(frozen=True, slots=True)
class Call:
    at: datetime
    action: str  # "fire" | "stop"


class MockBuzzer:
    """In-memory `Buzzer`. `firing` reflects the current state; `history`
    the full call timeline, timestamped by the injected clock, so a test
    can assert both "did it fire" and "did it fire at the right moment"."""

    def __init__(self, clock: Clock, id: str = "mock-buzzer-1", *, reachable: bool = True) -> None:
        self.id = id
        self._clock = clock
        self._reachable = reachable
        self.firing = False
        self.history: list[Call] = []

    async def fire(self, *, duration_s: float = 60.0) -> None:
        if not self._reachable:
            raise DeviceUnreachable(f"{self.id} is unreachable")
        self.firing = True
        self.history.append(Call(self._clock.now(), "fire"))

    async def stop(self) -> None:
        self.firing = False
        self.history.append(Call(self._clock.now(), "stop"))

    async def is_reachable(self) -> bool:
        return self._reachable

    async def close(self) -> None:
        self.firing = False

    def set_reachable(self, reachable: bool) -> None:
        """Test hook: simulate the GPIO pin (or the whole board) going bad."""
        self._reachable = reachable
