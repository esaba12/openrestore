"""Command-line entry point."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
from dataclasses import dataclass
from pathlib import Path

import structlog

from openrestore import __version__

logger = structlog.get_logger()

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_ROUTINES_DIR = _REPO_ROOT / "routines"
_DEFAULT_CONFIG_PATH = Path("/etc/openrestore/config.yaml")


@dataclass(slots=True)
class CliArgs:
    """Raw `serve` arguments. Every field a config.yaml key can also set
    defaults to `None` (never a baked-in literal) so `_serve()` can tell
    "not passed on the command line" apart from "explicitly set to this
    value" — required to implement docs/11-config-and-onboarding.md's
    precedence chain (`defaults < config.yaml < environment < CLI flags`)
    correctly. `mock_audio` is the one exception: no real audio driver is
    wired into the CLI at all yet, so there's no config-file equivalent to
    fall back to."""

    mock_light: bool = False
    mock_audio: bool = False
    lifx_mac: str | None = None
    lifx_ip: str | None = None
    buzzer_pin: int | None = None
    config_path: Path | None = _DEFAULT_CONFIG_PATH
    host: str | None = None
    port: int | None = None
    db: str | None = None
    tz: str | None = None
    bearer_token: str | None = None
    routines_dir: Path | None = None


async def _serve(args: CliArgs) -> None:
    # Imported lazily, inside the function that actually needs them, per
    # docs/00-overview.md rule 3 ("the daemon must start on any host") —
    # `--version`/`--help` must never require fastapi/uvicorn to import
    # cleanly, let alone a driver's hardware libraries.
    import uvicorn

    from openrestore.app import build_context, create_app
    from openrestore.core.clock import SystemClock
    from openrestore.core.config import config_exists, load_config

    file_config = load_config(args.config_path)
    has_file = args.config_path is not None and config_exists(args.config_path)

    host = args.host if args.host is not None else file_config.server.bind
    port = args.port if args.port is not None else file_config.server.port
    bearer_token = (
        args.bearer_token if args.bearer_token is not None else file_config.server.bearer_token
    )
    tz = args.tz if args.tz is not None else (file_config.timezone or "UTC")
    db = args.db
    if db is None:
        db = str(Path(file_config.paths.data) / "openrestore.db") if has_file else "openrestore.db"
    routines_dir = args.routines_dir
    if routines_dir is None:
        routines_dir = Path(file_config.paths.routines) if has_file else _DEFAULT_ROUTINES_DIR

    use_mock_light = args.mock_light
    lifx_mac = args.lifx_mac
    if not (use_mock_light or lifx_mac):
        # No CLI override — fall back to the config file's light binding.
        if file_config.light.driver == "lifx" and file_config.light.id:
            lifx_mac = file_config.light.id
        else:
            use_mock_light = True

    buzzer_pin = args.buzzer_pin
    if buzzer_pin is None and file_config.input.adapter == "gpio":
        buzzer_pin = file_config.input.gpio.buzzer

    logger.info(
        "daemon.starting",
        mock_light=use_mock_light,
        mock_audio=args.mock_audio,
        host=host,
        port=port,
        config_path=str(args.config_path) if has_file else None,
    )

    if not args.mock_audio:
        # No real audio driver is wired into the CLI yet. Refusing loudly
        # here beats silently doing nothing.
        raise SystemExit("openrestore serve currently requires --mock-audio")

    from openrestore.drivers.audio.mock import MockAudioOutput
    from openrestore.drivers.light.base import Light

    clock = SystemClock()
    audio = MockAudioOutput(clock, max_gain_db=file_config.audio.max_gain_db)

    if use_mock_light:
        from openrestore.drivers.light.mock import MockLight

        light: Light = MockLight(clock)
    else:
        assert lifx_mac is not None
        from openrestore.drivers.light.lifx import LifxDiscovery, LifxLight

        ip = args.lifx_ip
        if ip is None:
            refs = await LifxDiscovery.discover()
            match = next((r for r in refs if r.id == lifx_mac), None)
            if match is None:
                raise SystemExit(f"no LIFX bulb with MAC {lifx_mac} answered discovery on this LAN")
            ip = match.address
        light = await LifxLight.create(lifx_mac, ip, clock)

    from openrestore.drivers.buzzer.base import Buzzer
    from openrestore.drivers.buzzer.mock import MockBuzzer

    if buzzer_pin is None:
        buzzer: Buzzer = MockBuzzer(clock)
    else:
        from openrestore.drivers.buzzer.gpio import GpioBuzzer

        buzzer = GpioBuzzer(buzzer_pin, clock)

    ctx = await build_context(
        clock=clock,
        light=light,
        audio=audio,
        buzzer=buzzer,
        db_path=db,
        routines_dir=routines_dir,
        tz=tz,
        bearer_token=bearer_token,
        # No NTP/RTC watcher exists yet (docs/10-reliability.md, a later
        # task) to call `mark_clock_synced()` at the right moment, so a
        # freshly-booted SystemClock is trusted by default here rather than
        # refusing to ever fire alarms on every laptop/dev run.
        clock_synced=True,
    )
    app = create_app(ctx)

    server_config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(server_config)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    from openrestore.core.systemd_notify import notify, watchdog_interval_s, watchdog_loop

    server_task = asyncio.ensure_future(server.serve())
    for _ in range(200):  # up to 10s for uvicorn to finish binding
        if server.started or server_task.done():
            break
        await asyncio.sleep(0.05)
    notify("READY=1")  # no-op unless $NOTIFY_SOCKET is set (i.e. under systemd)

    watchdog_task: asyncio.Task[None] | None = None
    interval = watchdog_interval_s()
    if interval is not None:
        watchdog_task = asyncio.ensure_future(watchdog_loop(interval))

    try:
        await stop.wait()
        server.should_exit = True
        await server_task
    finally:
        if watchdog_task is not None:
            watchdog_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watchdog_task
        await light.close()
        await buzzer.close()
    logger.info("daemon.stopped")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="openrestore")
    parser.add_argument("--version", action="version", version=__version__)

    subparsers = parser.add_subparsers(dest="command")

    serve_parser = subparsers.add_parser("serve", help="Run the openrestore daemon")
    serve_parser.add_argument("--mock-light", action="store_true")
    serve_parser.add_argument("--mock-audio", action="store_true")
    serve_parser.add_argument(
        "--lifx-mac", default=None, help="MAC of a LIFX bulb to bind to (e.g. d0:73:d5:xx:xx:xx)"
    )
    serve_parser.add_argument(
        "--lifx-ip",
        default=None,
        help="Skip discovery and connect to this IP directly (still bound by --lifx-mac)",
    )
    serve_parser.add_argument(
        "--buzzer-pin",
        type=int,
        default=None,
        help="BCM GPIO pin for the fallback piezo buzzer (docs/10-reliability.md). "
        "Omit to use a mock buzzer, or set it via config.yaml's input.gpio.buzzer.",
    )
    serve_parser.add_argument(
        "--config",
        dest="config_path",
        type=Path,
        default=_DEFAULT_CONFIG_PATH,
        help="config.yaml path (docs/11-config-and-onboarding.md). Missing is not an "
        "error — every key falls back to its default.",
    )
    # None defaults throughout: "not passed" must be distinguishable from
    # "explicitly set to the CLI's own literal default" so config.yaml
    # values can fill the gap (see CliArgs's docstring).
    serve_parser.add_argument("--host", default=None)
    serve_parser.add_argument("--port", type=int, default=None)
    serve_parser.add_argument("--db", default=None)
    serve_parser.add_argument("--tz", default=None)
    serve_parser.add_argument("--bearer-token", default=None)
    serve_parser.add_argument("--routines-dir", type=Path, default=None)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "serve":
        cli_args = CliArgs(
            mock_light=args.mock_light,
            mock_audio=args.mock_audio,
            lifx_mac=args.lifx_mac,
            lifx_ip=args.lifx_ip,
            buzzer_pin=args.buzzer_pin,
            config_path=args.config_path,
            host=args.host,
            port=args.port,
            db=args.db,
            tz=args.tz,
            bearer_token=args.bearer_token,
            routines_dir=args.routines_dir,
        )
        asyncio.run(_serve(cli_args))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
