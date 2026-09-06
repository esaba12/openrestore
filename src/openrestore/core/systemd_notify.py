"""sd_notify: tells systemd the daemon is up, and keeps pinging it, per
docs/12-packaging-deployment.md's `Type=notify` + `WatchdogSec=30` unit
("means a wedged event loop gets restarted, not just a crashed process").

Pure stdlib (a `SOCK_DGRAM` write to `$NOTIFY_SOCKET`) — no
`systemd-python`/`sdnotify` dependency, and every function here is a no-op
when the daemon isn't actually running under systemd (every dev run, every
test, `--mock-light` on a laptop), since neither `$NOTIFY_SOCKET` nor
`$WATCHDOG_USEC` is set in that case."""

from __future__ import annotations

import asyncio
import os
import socket


def notify(state: str) -> None:
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]  # Linux abstract namespace socket
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        sock.sendto(state.encode(), address)
    except OSError:
        pass
    finally:
        sock.close()


def watchdog_interval_s() -> float | None:
    """Half of `WATCHDOG_USEC` — systemd sets this env var (and only this
    one, regardless of `NOTIFY_SOCKET`) when the unit configures
    `WatchdogSec`, and documents pinging at under half the timeout as the
    convention every `sd_notify(WATCHDOG=1)` caller should follow."""
    raw = os.environ.get("WATCHDOG_USEC")
    if not raw:
        return None
    try:
        return int(raw) / 1_000_000 / 2
    except ValueError:
        return None


async def watchdog_loop(interval_s: float) -> None:
    """Ping systemd every `interval_s`, forever, until cancelled. A
    genuinely wedged event loop never gets to run this coroutine's
    `asyncio.sleep`, which is exactly what makes the mechanism work: no
    ping for `WatchdogSec` means systemd kills and restarts the unit."""
    while True:
        await asyncio.sleep(interval_s)
        notify("WATCHDOG=1")
