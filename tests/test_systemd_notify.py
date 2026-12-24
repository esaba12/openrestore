"""`core/systemd_notify.py`: the sd_notify protocol docs/12-packaging-deployment.md's
`Type=notify` + `WatchdogSec` unit needs. No systemd in this sandbox, so
`notify()` is verified against a real Unix datagram socket standing in for
`$NOTIFY_SOCKET` — that's the entire protocol; there's nothing systemd-side
left to fake."""

from __future__ import annotations

import socket
import tempfile
from pathlib import Path

import pytest

from openrestore.core.systemd_notify import notify, watchdog_interval_s


def test_notify_is_a_no_op_without_notify_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    notify("READY=1")  # must not raise


def test_notify_sends_the_state_to_the_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    # AF_UNIX paths have a short OS-level length limit (~104 bytes on
    # macOS) — tests/test_audio_mpv.py hit the same issue with pytest's
    # nested `tmp_path`, so this uses the system temp dir directly too.
    sock_path = Path(tempfile.gettempdir()) / "ort-notify-test.sock"
    sock_path.unlink(missing_ok=True)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    server.bind(str(sock_path))
    try:
        monkeypatch.setenv("NOTIFY_SOCKET", str(sock_path))
        notify("READY=1")
        server.settimeout(2.0)
        data, _addr = server.recvfrom(1024)
        assert data == b"READY=1"
    finally:
        server.close()
        sock_path.unlink(missing_ok=True)


def test_watchdog_interval_is_half_of_watchdog_usec(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WATCHDOG_USEC", "30000000")  # 30s, matching deploy/openrestore.service
    assert watchdog_interval_s() == 15.0


def test_watchdog_interval_is_none_without_the_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WATCHDOG_USEC", raising=False)
    assert watchdog_interval_s() is None


def test_watchdog_interval_is_none_on_garbage_input(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WATCHDOG_USEC", "not-a-number")
    assert watchdog_interval_s() is None


def test_notify_swallows_a_dead_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    # A stale NOTIFY_SOCKET (systemd gone) must never take the alarm clock down.
    monkeypatch.setenv("NOTIFY_SOCKET", str(Path(tempfile.gettempdir()) / "ort-no-such.sock"))
    notify("READY=1")  # must not raise


async def test_watchdog_loop_pings_until_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from openrestore.core import systemd_notify

    pings: list[str] = []
    monkeypatch.setattr(systemd_notify, "notify", pings.append)
    task = asyncio.create_task(systemd_notify.watchdog_loop(0.01))
    await asyncio.sleep(0.08)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(pings) >= 2
    assert set(pings) == {"WATCHDOG=1"}
