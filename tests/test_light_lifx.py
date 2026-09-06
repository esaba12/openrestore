"""`LifxLight` against a fake LIFX bulb speaking the real wire protocol over
loopback UDP — there's no physical bulb available in this environment (see
hardware/bulb-compatibility.md), so this is the strongest verification
possible without one: real packets, real `struct` encoding, real asyncio
sockets, just not a real radio at the other end. It exercises the same
`LightConformanceSuite` `MockLight` runs (docs/02-light-driver.md
"Acceptance criteria": "Two real drivers + mock pass an identical
conformance test suite")."""

from __future__ import annotations

import asyncio
import struct
from collections.abc import AsyncIterator

import pytest

from openrestore.core.clock import FakeClock
from openrestore.core.errors import DeviceUnreachable
from openrestore.drivers.light.base import LightRef, LightState
from openrestore.drivers.light.lifx import (
    _HEADER_SIZE,
    _MSG_ACKNOWLEDGEMENT,
    _MSG_GET_COLOR,
    _MSG_GET_SERVICE,
    _MSG_LIGHT_STATE,
    _MSG_SET_COLOR,
    _MSG_SET_LIGHT_POWER,
    _MSG_STATE_SERVICE,
    LifxDiscovery,
    LifxLight,
    _DiscoveryProtocol,
    _pack_header,
    _unpack_header,
)
from tests.conformance.light import LightConformanceSuite

_FAKE_MAC = "d0:73:d5:00:01:02"


class _FakeLifxBulb(asyncio.DatagramProtocol):
    """The minimum slice of a real LIFX bulb's protocol behavior: answers
    GetService/GetColor, applies SetColor/SetLightPower, and acks them when
    asked — enough to drive `LifxLight`'s real wire code end to end."""

    def __init__(self, mac: str = _FAKE_MAC) -> None:
        self.mac = mac
        self.hue = 0
        self.saturation = 0
        self.brightness = 0
        self.kelvin = 3500
        self.power = 0
        self.transport: asyncio.DatagramTransport | None = None
        self.received_types: list[int] = []
        self.sent_packets = 0
        self.drop = False

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.drop or len(data) < _HEADER_SIZE or self.transport is None:
            return
        sequence, _mac, msg_type, source = _unpack_header(data)
        ack_required = bool(data[22] & 0b10)
        payload = data[_HEADER_SIZE:]
        self.received_types.append(msg_type)

        reply_type: int | None = None
        reply_payload = b""
        if msg_type == _MSG_GET_SERVICE:
            reply_type = _MSG_STATE_SERVICE
            reply_payload = struct.pack("<BI", 1, self.transport.get_extra_info("sockname")[1])
        elif msg_type == _MSG_GET_COLOR:
            reply_type = _MSG_LIGHT_STATE
            reply_payload = self._state_payload()
        elif msg_type == _MSG_SET_COLOR:
            _reserved, hue, sat, bri, kelvin, _duration = struct.unpack("<BHHHHI", payload)
            self.hue, self.saturation, self.brightness, self.kelvin = hue, sat, bri, kelvin
            if ack_required:
                reply_type = _MSG_ACKNOWLEDGEMENT
        elif msg_type == _MSG_SET_LIGHT_POWER:
            level, _duration = struct.unpack("<HI", payload)
            self.power = level
            if ack_required:
                reply_type = _MSG_ACKNOWLEDGEMENT

        if reply_type is not None:
            header = _pack_header(
                payload_size=len(reply_payload),
                source=source,
                target_mac=self.mac,
                tagged=False,
                ack_required=False,
                sequence=sequence,
                msg_type=reply_type,
            )
            self.transport.sendto(header + reply_payload, addr)
            self.sent_packets += 1

    def _state_payload(self) -> bytes:
        return struct.pack(
            "<HHHHhH32sQ",
            self.hue,
            self.saturation,
            self.brightness,
            self.kelvin,
            0,
            self.power,
            b"\x00" * 32,
            0,
        )


async def _start_fake_bulb(mac: str = _FAKE_MAC) -> tuple[_FakeLifxBulb, int]:
    loop = asyncio.get_running_loop()
    bulb = _FakeLifxBulb(mac)
    transport, _protocol = await loop.create_datagram_endpoint(
        lambda: bulb, local_addr=("127.0.0.1", 0)
    )
    port = transport.get_extra_info("sockname")[1]
    return bulb, port


@pytest.fixture
async def fake_bulb() -> AsyncIterator[tuple[_FakeLifxBulb, int]]:
    bulb, port = await _start_fake_bulb()
    try:
        yield bulb, port
    finally:
        if bulb.transport is not None:
            bulb.transport.close()


# --- conformance -----------------------------------------------------------


class TestLifxLightConformance(LightConformanceSuite):
    @pytest.fixture
    async def light(
        self, fake_bulb: tuple[_FakeLifxBulb, int], fake_clock: FakeClock
    ) -> AsyncIterator[LifxLight]:
        _bulb, port = fake_bulb
        lifx_light = await LifxLight.create(_FAKE_MAC, "127.0.0.1", fake_clock, port=port)
        try:
            yield lifx_light
        finally:
            await lifx_light.close()


# --- protocol-level behavior -------------------------------------------------


async def test_apply_snap_acks_and_updates_the_bulb(
    fake_bulb: tuple[_FakeLifxBulb, int], fake_clock: FakeClock
) -> None:
    bulb, port = fake_bulb
    light = await LifxLight.create(_FAKE_MAC, "127.0.0.1", fake_clock, port=port)
    try:
        state = LightState(on=True, brightness=0.5, cct=3000, rgb=None)
        await light.apply(state, transition_ms=0)
        assert bulb.power == 65535
        assert bulb.brightness == round(0.5 * 65535)
        assert bulb.kelvin == 3000
        assert await light.get() == state
    finally:
        await light.close()


async def test_ramp_ticks_are_fire_and_forget_and_dont_resend_power(
    fake_bulb: tuple[_FakeLifxBulb, int], fake_clock: FakeClock
) -> None:
    """Mirrors docs/02's 30-min-ramp packet budget: turn on once, then step
    color only, well under 200 packets sent by the driver."""
    bulb, port = fake_bulb
    light = await LifxLight.create(_FAKE_MAC, "127.0.0.1", fake_clock, port=port)
    try:
        await light.apply(LightState(on=True, brightness=0.01, cct=1500, rgb=None), transition_ms=0)
        power_commands_before = bulb.received_types.count(_MSG_SET_LIGHT_POWER)

        for i in range(120):  # a 30-min ramp at a 15s step interval
            brightness = 0.01 + (i / 120) * 0.99
            await light.apply(
                LightState(on=True, brightness=brightness, cct=1500 + i * 30, rgb=None),
                transition_ms=16_500,
            )
        await asyncio.sleep(0.05)  # let fire-and-forget datagrams land

        power_commands_after = bulb.received_types.count(_MSG_SET_LIGHT_POWER)
        color_commands = bulb.received_types.count(_MSG_SET_COLOR)
        assert power_commands_after == power_commands_before  # no redundant on/off resends
        assert color_commands == 121
        assert bulb.brightness == round((0.01 + (119 / 120) * 0.99) * 65535)
    finally:
        await light.close()


async def test_unplugged_bulb_is_unreachable_and_ramp_tick_does_not_raise(
    fake_bulb: tuple[_FakeLifxBulb, int], fake_clock: FakeClock
) -> None:
    bulb, port = fake_bulb
    light = await LifxLight.create(_FAKE_MAC, "127.0.0.1", fake_clock, port=port)
    try:
        bulb.drop = True
        assert await light.is_reachable() is False
        # A fire-and-forget ramp tick must not raise even though nothing
        # answers — the routine survives (docs/02's unplug acceptance test).
        tick = LightState(on=True, brightness=0.4, cct=2000, rgb=None)
        await light.apply(tick, transition_ms=16_500)
    finally:
        bulb.drop = False
        await light.close()


async def test_unplugged_bulb_raises_on_a_snap_apply(
    fake_bulb: tuple[_FakeLifxBulb, int], fake_clock: FakeClock
) -> None:
    bulb, port = fake_bulb
    light = await LifxLight.create(_FAKE_MAC, "127.0.0.1", fake_clock, port=port)
    try:
        bulb.drop = True
        snap = LightState(on=True, brightness=0.4, cct=2000, rgb=None)
        with pytest.raises(DeviceUnreachable):
            await light.apply(snap, transition_ms=0)
    finally:
        bulb.drop = False
        await light.close()


async def test_rediscover_once_rebinds_when_discovery_reports_a_new_address(
    fake_clock: FakeClock,
) -> None:
    """Real DHCP-moved-the-IP rebinding can't be exercised with two distinct
    loopback addresses portably (binding a second one, e.g. 127.0.0.2,
    needs an interface alias this sandbox doesn't have) — so `self._ip` is
    pointed at a sentinel "stale" address first, making discovery's real
    `127.0.0.1` look like a change. That still exercises the actual branch
    under test: `_rediscover_once` sees `ref.address != self._ip`, closes
    the old transport, and reconnects via `_connect()`."""
    bulb_a, port_a = await _start_fake_bulb()
    bulb_b, port_b = await _start_fake_bulb()
    light = await LifxLight.create(_FAKE_MAC, "127.0.0.1", fake_clock, port=port_a)
    try:
        light._ip = "10.0.0.99"  # noqa: SLF001 — pretend we're bound to a stale address
        light._port = port_b  # noqa: SLF001 — routes the "rediscovered" address to bulb_b

        async def fake_discover(timeout_s: float = 5.0) -> list[LightRef]:
            return [LightRef(id=_FAKE_MAC, address="127.0.0.1")]

        LifxDiscovery.discover = staticmethod(fake_discover)  # type: ignore[method-assign]
        try:
            await light._rediscover_once()  # noqa: SLF001
            assert light._ip == "127.0.0.1"  # noqa: SLF001
            snap = LightState(on=True, brightness=0.5, cct=3000, rgb=None)
            await light.apply(snap, transition_ms=0)
            assert bulb_b.brightness == round(0.5 * 65535)
            assert bulb_a.brightness == 0  # untouched — traffic went to bulb_b after rebind
        finally:
            del LifxDiscovery.discover
    finally:
        await light.close()
        if bulb_a.transport is not None:
            bulb_a.transport.close()
        if bulb_b.transport is not None:
            bulb_b.transport.close()


# --- discovery parsing (no real broadcast in tests) --------------------------


def test_discovery_protocol_parses_state_service_replies() -> None:
    found: dict[str, LightRef] = {}
    protocol = _DiscoveryProtocol(found)
    header = _pack_header(
        payload_size=5,
        source=42,
        target_mac=_FAKE_MAC,
        tagged=False,
        ack_required=False,
        sequence=0,
        msg_type=_MSG_STATE_SERVICE,
    )
    payload = struct.pack("<BI", 1, 56700)
    protocol.datagram_received(header + payload, ("192.168.1.50", 56700))

    assert found == {_FAKE_MAC: LightRef(id=_FAKE_MAC, address="192.168.1.50")}


def test_header_round_trips_mac_and_sequence() -> None:
    header = _pack_header(
        payload_size=0,
        source=7,
        target_mac=_FAKE_MAC,
        tagged=False,
        ack_required=True,
        sequence=200,
        msg_type=_MSG_GET_COLOR,
    )
    sequence, mac, msg_type, source = _unpack_header(header)
    assert (sequence, mac, msg_type, source) == (200, _FAKE_MAC, _MSG_GET_COLOR, 7)
