"""`core/health.py::_power_check`: the Pi-only `vcgencmd get_throttled` probe.
Every non-Pi host must report "not applicable", never a false ok or a failure."""

from __future__ import annotations

import subprocess
from typing import Any

import pytest

from openrestore.core import health


def _fake_run(returncode: int, stdout: str):
    def run(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")

    return run


def test_power_check_is_not_applicable_without_vcgencmd(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*_a: Any, **_k: Any) -> None:
        raise FileNotFoundError("vcgencmd")

    monkeypatch.setattr(health.subprocess, "run", missing)
    assert health._power_check() == {"ok": None, "throttled": None}  # pyright: ignore[reportPrivateUsage]


def test_power_check_is_not_applicable_on_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(*_a: Any, **_k: Any) -> None:
        raise subprocess.TimeoutExpired(cmd="vcgencmd", timeout=2.0)

    monkeypatch.setattr(health.subprocess, "run", hang)
    assert health._power_check() == {"ok": None, "throttled": None}  # pyright: ignore[reportPrivateUsage]


def test_power_check_is_not_applicable_on_nonzero_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health.subprocess, "run", _fake_run(1, ""))
    assert health._power_check() == {"ok": None, "throttled": None}  # pyright: ignore[reportPrivateUsage]


def test_power_check_ok_when_not_throttled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health.subprocess, "run", _fake_run(0, "throttled=0x0\n"))
    assert health._power_check() == {"ok": True, "throttled": "0x0"}  # pyright: ignore[reportPrivateUsage]


def test_power_check_fails_when_throttled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health.subprocess, "run", _fake_run(0, "throttled=0x50005\n"))
    assert health._power_check() == {"ok": False, "throttled": "0x50005"}  # pyright: ignore[reportPrivateUsage]
