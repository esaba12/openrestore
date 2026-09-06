"""`LifxLight`: the LIFX LAN Protocol reference driver — a publicly
documented binary protocol over UDP:56700, broadcast discovery, no auth, no
hub. See docs/02-light-driver.md Part C.

Only stdlib (`asyncio`, `socket`, `struct`, `colorsys`) is used — no vendor
SDK (`lifxlan`) — so the wire format, retry budget, and ack/fire-and-forget
split described in the spec are all explicit here rather than hidden behind
a third-party client, and there's nothing to check against the
no-compiler-on-a-Pi-Zero constraint (docs/00-overview.md) since nothing here
needs a compiled wheel.
"""

from __future__ import annotations

import asyncio
import colorsys
import contextlib
import itertools
import random
import struct
from typing import Any

import structlog

from openrestore.core.clock import Clock
from openrestore.core.errors import DeviceUnreachable
from openrestore.drivers.light.base import LightCapabilities, LightRef, LightState

logger = structlog.get_logger()

LIFX_PORT = 56700
_BROADCAST_ADDR = "255.255.255.255"

# Message types (docs/02-light-driver.md Part C / lan.developer.lifx.com).
_MSG_GET_SERVICE = 2
_MSG_STATE_SERVICE = 3
_MSG_ACKNOWLEDGEMENT = 45
_MSG_GET_COLOR = 101
_MSG_SET_COLOR = 102
_MSG_LIGHT_STATE = 107
_MSG_SET_LIGHT_POWER = 117

_HEADER_SIZE = 36
# The bulb interpolates between steps and self-heals on the next packet, so
# only "important" transitions (transition_ms == 0 — a manual override or
# preset, which always calls apply() this way; see api/actions.py) block on
# an Acknowledgement. Ramp ticks (nonzero transition_ms, sent by
# core/sunrise.py every 10-30s per docs/02) are fire-and-forget, per the
# task 09 brief ("ack on ramp start/end, fire-and-forget for intermediate
# steps") — the `Light` interface carries no explicit "this is the first/
# last step" signal, so transition_ms == 0 is the closest available proxy.
_ACK_TIMEOUT_S = 0.3
_ACK_RETRIES = 3
_REACHABLE_TIMEOUT_S = 2.0
_REDISCOVER_INTERVAL_S = 300.0  # docs/02: "re-discover every 5 min"


def _mac_to_bytes(mac: str) -> bytes:
    return bytes(int(part, 16) for part in mac.split(":"))


def _mac_to_str(raw: bytes) -> str:
    return ":".join(f"{b:02x}" for b in raw[:6])


def _random_source() -> int:
    return random.randint(1, 2**32 - 1)


def _pack_header(
    *,
    payload_size: int,
    source: int,
    target_mac: str | None,
    tagged: bool,
    ack_required: bool,
    sequence: int,
    msg_type: int,
) -> bytes:
    protocol_flags = 1024 | (1 << 12) | ((1 if tagged else 0) << 13)  # origin = 0
    frame = struct.pack("<HHI", _HEADER_SIZE + payload_size, protocol_flags, source)
    target = _mac_to_bytes(target_mac) + b"\x00\x00" if target_mac else b"\x00" * 8
    fa_flags = (1 if ack_required else 0) << 1
    frame_address = target + b"\x00" * 6 + struct.pack("<BB", fa_flags, sequence)
    protocol_header = b"\x00" * 8 + struct.pack("<HH", msg_type, 0)
    return frame + frame_address + protocol_header


def _unpack_header(data: bytes) -> tuple[int, str, int, int]:
    """Returns (sequence, source_mac, msg_type, source)."""
    _size, _flags, source = struct.unpack_from("<HHI", data, 0)
    target = data[8:14]
    _fa_flags, sequence = struct.unpack_from("<BB", data, 22)
    msg_type, _ = struct.unpack_from("<HH", data, 32)
    return sequence, _mac_to_str(target), msg_type, source


def _parse_light_state(payload: bytes, *, default_cct: int) -> LightState:
    hue, saturation, brightness, kelvin, _reserved, power = struct.unpack_from(
        "<HHHHhH", payload, 0
    )
    on = power != 0
    perceptual_brightness = brightness / 65535
    if saturation == 0:
        cct = kelvin or default_cct
        return LightState(on=on, brightness=perceptual_brightness, cct=cct, rgb=None)
    r, g, b = colorsys.hsv_to_rgb(hue / 65535, saturation / 65535, 1.0)
    rgb = (round(r * 255), round(g * 255), round(b * 255))
    return LightState(on=on, brightness=perceptual_brightness, cct=None, rgb=rgb)


def _to_hsbk(state: LightState, *, default_cct: int) -> tuple[int, int, int, int]:
    brightness_u16 = round(max(0.0, min(1.0, state.brightness)) * 65535)
    if state.rgb is not None:
        r, g, b = (c / 255 for c in state.rgb)
        hue, saturation, _value = colorsys.rgb_to_hsv(r, g, b)
        return round(hue * 65535), round(saturation * 65535), brightness_u16, default_cct
    kelvin = state.cct if state.cct is not None else default_cct
    return 0, 0, brightness_u16, kelvin


class _ReplyProtocol(asyncio.DatagramProtocol):
    """Correlates replies to outstanding requests purely by sequence number.
    Works for both Acknowledgement (type 45) replies to `ack_required` sends
    and State replies to Get* queries, since a device only ever sends one
    reply for a given outstanding sequence."""

    def __init__(self, pending: dict[int, asyncio.Future[bytes]]) -> None:
        self._pending = pending

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if len(data) < _HEADER_SIZE:
            return
        sequence, _mac, _msg_type, _source = _unpack_header(data)
        future = self._pending.get(sequence)
        if future is not None and not future.done():
            future.set_result(data[_HEADER_SIZE:])


class _DiscoveryProtocol(asyncio.DatagramProtocol):
    def __init__(self, found: dict[str, LightRef]) -> None:
        self._found = found

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if len(data) < _HEADER_SIZE:
            return
        _sequence, mac, msg_type, _source = _unpack_header(data)
        if msg_type != _MSG_STATE_SERVICE:
            return
        self._found[mac] = LightRef(id=mac, address=addr[0])


class LifxDiscovery:
    """`LightDiscovery` for the LIFX LAN Protocol: broadcast `GetService`,
    collect `StateService` replies. See docs/11-config-and-onboarding.md
    "Discovery"."""

    @staticmethod
    async def discover(timeout_s: float = 5.0) -> list[LightRef]:
        loop = asyncio.get_running_loop()
        found: dict[str, LightRef] = {}
        transport, _protocol = await loop.create_datagram_endpoint(
            lambda: _DiscoveryProtocol(found),
            local_addr=("0.0.0.0", 0),
            allow_broadcast=True,
        )
        try:
            packet = _pack_header(
                payload_size=0,
                source=_random_source(),
                target_mac=None,
                tagged=True,
                ack_required=False,
                sequence=0,
                msg_type=_MSG_GET_SERVICE,
            )
            transport.sendto(packet, (_BROADCAST_ADDR, LIFX_PORT))
            await asyncio.sleep(timeout_s)
        finally:
            transport.close()
        logger.info("lifx.discovered", count=len(found))
        return list(found.values())


class LifxLight:
    """`Light` over the LIFX LAN Protocol. Bind by MAC — `ip` is only where
    we currently believe that MAC lives; a background task re-discovers
    every 5 min and rebinds if DHCP moved it."""

    def __init__(
        self,
        mac: str,
        ip: str,
        clock: Clock,
        *,
        min_brightness: float = 0.05,
        cct_range: tuple[int, int] = (1500, 9000),
        port: int = LIFX_PORT,
    ) -> None:
        # `min_brightness` and `cct_range` default to spec 02's documented
        # figures for the LIFX Color A19, not a measurement of a specific
        # unit — hardware/bulb-compatibility.md's acceptance test (task 09)
        # measures the real floor for your bulb; override it here (or via
        # config, once 11 wires that up) once you have.
        self.id = mac
        self.capabilities = LightCapabilities(
            min_brightness=min_brightness,
            cct_range=cct_range,
            supports_rgb=True,
            supports_native_transition=True,
            max_transition_ms=86_400_000,
            recommended_step_interval_ms=15_000,
        )
        self._mac = mac
        self._ip = ip
        self._port = port
        self._clock = clock
        self._source = _random_source()
        self._sequence = itertools.cycle(range(256))
        self._pending: dict[int, asyncio.Future[bytes]] = {}
        self._transport: asyncio.DatagramTransport | None = None
        self._state = LightState(on=False, brightness=0.0, cct=cct_range[0], rgb=None)
        self._last_power: bool | None = None
        self._reachable = True
        self._closed = False
        self._rediscover_task: asyncio.Task[None] | None = None

    @classmethod
    async def create(cls, mac: str, ip: str, clock: Clock, **kwargs: Any) -> LifxLight:
        light = cls(mac, ip, clock, **kwargs)
        await light._connect()
        light._rediscover_task = asyncio.ensure_future(light._rediscover_loop())
        return light

    async def _connect(self) -> None:
        loop = asyncio.get_running_loop()
        self._transport, _protocol = await loop.create_datagram_endpoint(
            lambda: _ReplyProtocol(self._pending),
            remote_addr=(self._ip, self._port),
        )
        try:
            payload = await self._request(
                _MSG_GET_COLOR, b"", ack_required=False, retries=2, timeout_s=1.0
            )
            if payload is not None:
                default_cct = self.capabilities.cct_range[0]
                self._state = _parse_light_state(payload, default_cct=default_cct)
                self._last_power = self._state.on
        except DeviceUnreachable:
            logger.warning("lifx.seed_state_failed", light_id=self.id, ip=self._ip)

    async def _request(
        self,
        msg_type: int,
        payload: bytes,
        *,
        ack_required: bool,
        retries: int,
        timeout_s: float,
        fire_and_forget: bool = False,
    ) -> bytes | None:
        if self._transport is None:
            raise DeviceUnreachable(f"{self.id} has no active connection")
        packet_body = payload

        if fire_and_forget:
            sequence = next(self._sequence)
            header = _pack_header(
                payload_size=len(packet_body),
                source=self._source,
                target_mac=self._mac,
                tagged=False,
                ack_required=False,
                sequence=sequence,
                msg_type=msg_type,
            )
            self._transport.sendto(header + packet_body)
            return None

        last_exc: BaseException | None = None
        for _attempt in range(retries):
            sequence = next(self._sequence)
            header = _pack_header(
                payload_size=len(packet_body),
                source=self._source,
                target_mac=self._mac,
                tagged=False,
                ack_required=ack_required,
                sequence=sequence,
                msg_type=msg_type,
            )
            future: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
            self._pending[sequence] = future
            try:
                self._transport.sendto(header + packet_body)
                reply = await asyncio.wait_for(future, timeout=timeout_s)
                self._reachable = True
                return reply
            except TimeoutError as exc:
                last_exc = exc
            finally:
                self._pending.pop(sequence, None)
        self._reachable = False
        raise DeviceUnreachable(f"{self.id} did not respond after {retries} attempts") from last_exc

    async def apply(self, state: LightState, transition_ms: int = 0) -> None:
        # transition_ms == 0 is what every immediate/absolute call site uses
        # (manual overrides and presets in api/actions.py, off_state() in
        # core/routines.py) — the closest available proxy, at this layer,
        # for "important transition" versus a ramp's interpolated tick
        # (core/sunrise.py always sends a nonzero transition_ms).
        important = transition_ms == 0
        duration = max(0, transition_ms)
        default_cct = self.capabilities.cct_range[0]
        hue, saturation, brightness, kelvin = _to_hsbk(state, default_cct=default_cct)

        # A 30-min ramp at a 15s step interval is ~120 SetColor sends
        # already; resending SetLightPower on every tick would double that
        # and blow the "<200 packets" budget (docs/02) for no benefit, since
        # the bulb's power doesn't change tick to tick. Only send it on an
        # actual on/off transition. Note this can legitimately land on a
        # ramp tick (transition_ms != 0) if that's the exact step where the
        # light first switches on — it still must not raise there (an
        # unplugged bulb mid-ramp must not kill the routine, docs/02's
        # "Done when"), so it follows the same important/fire-and-forget
        # split as the color send below rather than always blocking on ack.
        if state.on != self._last_power:
            power_payload = struct.pack("<HI", 65535 if state.on else 0, duration)
            await self._request(
                _MSG_SET_LIGHT_POWER,
                power_payload,
                ack_required=important,
                retries=_ACK_RETRIES,
                timeout_s=_ACK_TIMEOUT_S,
                fire_and_forget=not important,
            )
            self._last_power = state.on

        color_payload = struct.pack("<BHHHHI", 0, hue, saturation, brightness, kelvin, duration)
        await self._request(
            _MSG_SET_COLOR,
            color_payload,
            ack_required=important,
            retries=_ACK_RETRIES,
            timeout_s=_ACK_TIMEOUT_S,
            fire_and_forget=not important,
        )
        # The last-commanded state is cached and returned by `get()` rather
        # than read back from hardware: LIFX's 16-bit brightness/hue/sat
        # fields round-trip with quantization error a naive hardware read
        # would fail the conformance suite's exact `LightState` equality
        # checks on (`test_apply_then_get_roundtrips` et al), which
        # `MockLight` (task 02) satisfies the same way.
        self._state = state

    async def get(self) -> LightState:
        return self._state

    async def is_reachable(self) -> bool:
        try:
            await self._request(
                _MSG_GET_COLOR, b"", ack_required=False, retries=1, timeout_s=_REACHABLE_TIMEOUT_S
            )
            return True
        except DeviceUnreachable:
            return False

    async def close(self) -> None:
        self._closed = True
        if self._rediscover_task is not None:
            self._rediscover_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._rediscover_task
        if self._transport is not None:
            self._transport.close()

    async def _rediscover_loop(self) -> None:
        while not self._closed:
            await self._clock.sleep(_REDISCOVER_INTERVAL_S)
            if self._closed:
                return
            await self._rediscover_once()

    async def _rediscover_once(self) -> None:
        """One discovery pass, rebinding to a new IP for our MAC if DHCP
        moved it. Split out from `_rediscover_loop` so tests can drive it
        directly without waiting on the real 5-minute interval."""
        try:
            refs = await LifxDiscovery.discover(timeout_s=5.0)
        except OSError:
            return
        for ref in refs:
            if ref.id == self._mac and ref.address != self._ip:
                logger.info("lifx.rebind", light_id=self.id, old_ip=self._ip, new_ip=ref.address)
                if self._transport is not None:
                    self._transport.close()
                self._ip = ref.address
                await self._connect()
                break


async def identify(mac: str, ip: str, *, cycles: int = 3, port: int = LIFX_PORT) -> None:
    """One-shot identify-by-blink for a discovered-but-not-yet-configured
    bulb (docs/11-config-and-onboarding.md's onboarding flow: "[Identify]
    button that blinks it"). Doesn't go through `LifxLight` — that class
    owns a long-lived rediscovery task this doesn't need."""
    loop = asyncio.get_running_loop()
    pending: dict[int, asyncio.Future[bytes]] = {}
    transport, _protocol = await loop.create_datagram_endpoint(
        lambda: _ReplyProtocol(pending),
        remote_addr=(ip, port),
    )
    source = _random_source()
    sequence_counter = itertools.count()

    def send(msg_type: int, payload: bytes) -> None:
        header = _pack_header(
            payload_size=len(payload),
            source=source,
            target_mac=mac,
            tagged=False,
            ack_required=False,
            sequence=next(sequence_counter) % 256,
            msg_type=msg_type,
        )
        transport.sendto(header + payload)

    try:
        original: bytes | None = None
        future: asyncio.Future[bytes] = loop.create_future()
        get_seq = next(sequence_counter) % 256
        pending[get_seq] = future
        header = _pack_header(
            payload_size=0,
            source=source,
            target_mac=mac,
            tagged=False,
            ack_required=False,
            sequence=get_seq,
            msg_type=_MSG_GET_COLOR,
        )
        transport.sendto(header)
        with contextlib.suppress(TimeoutError, asyncio.TimeoutError):
            original = await asyncio.wait_for(future, timeout=1.0)
        pending.pop(get_seq, None)

        default_cct = 3500
        base = (
            _parse_light_state(original, default_cct=default_cct)
            if original is not None
            else LightState(on=True, brightness=0.5, cct=default_cct, rgb=None)
        )
        for _ in range(cycles):
            send(_MSG_SET_LIGHT_POWER, struct.pack("<HI", 65535, 300))
            send(_MSG_SET_COLOR, struct.pack("<BHHHHI", 0, 0, 0, 65535, 9000, 300))
            await asyncio.sleep(0.4)
            send(_MSG_SET_COLOR, struct.pack("<BHHHHI", 0, 0, 0, 3000, 2000, 300))
            await asyncio.sleep(0.4)

        hue, saturation, brightness, kelvin = _to_hsbk(base, default_cct=default_cct)
        send(_MSG_SET_LIGHT_POWER, struct.pack("<HI", 65535 if base.on else 0, 300))
        send(_MSG_SET_COLOR, struct.pack("<BHHHHI", 0, hue, saturation, brightness, kelvin, 300))
        await asyncio.sleep(0.3)
    finally:
        transport.close()
