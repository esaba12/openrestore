"""Buzzer driver Protocol: the last-resort fallback device in
docs/10-reliability.md's failure chain (`light + audio -> audio only ->
buzzer -> logged failure`). A separate device type from `AudioOutput` —
it's a GPIO piezo, not a playback pipeline — even though
`AudioOutput.engage_fallback()` (task 06) anticipated this need; that stub
predates this task's design and is superseded by this standalone driver
rather than called, since the buzzer must still work when the *audio*
device is the thing that's gone."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class Buzzer(Protocol):
    id: str

    async def fire(self, *, duration_s: float = 60.0) -> None:
        """Start buzzing (a repeating beep pattern), for up to `duration_s`
        or until `stop()` is called, whichever comes first. Idempotent:
        calling it again while already firing just extends/restarts the
        timeout."""
        ...

    async def stop(self) -> None:
        """Silence the buzzer. A no-op if it isn't firing."""
        ...

    async def is_reachable(self) -> bool:
        """Whether the GPIO pin is actually drivable right now — the
        preflight check in docs/10-reliability.md ("Fallback buzzer
        present"), a real check, not a cached flag."""
        ...

    async def close(self) -> None: ...
