# Bulb compatibility

Results of the mandatory acceptance test from `docs/02-light-driver.md` Part A
and `tasks/09-lifx-driver.md`, run against a specific physical unit before
building anything on top of it. **No physical bulb has been tested yet** —
this is the template to fill in once one is on the LAN; every row below is a
placeholder, not a measurement.

## Unit under test

| Field | Value |
|---|---|
| Model | _(e.g. LIFX Color A19, LIFX Everyday)_ |
| Firmware version | _(from the LIFX app, or `GetVersion`/`GetHostFirmware` over LAN)_ |
| Purchased | _(date, retailer)_ |
| MAC | _(from discovery — `openrestore` logs it, or the LIFX app)_ |

## 1 — Dimming floor

Set to lowest non-zero brightness at lowest CCT, in a dark room.

- [ ] Candle-like (usable as a sunrise minute-zero starting point)
- [ ] Reading-lamp-bright (**fails the test — stop and reconsider the bulb**)

Measured floor: `___%` UI brightness / `___` raw 16-bit value, subjectively described as: _______

**If this fails, stop here** — do not proceed to the packet/power-cycle tests or start building the driver against this unit.

## 2 — Flicker (PWM) at low brightness

Phone camera pointed at the bulb, rolling-shutter test at three brightness levels.

| Brightness | Banding visible? | Notes |
|---|---|---|
| 5% | | |
| 10% | | |
| 20% | | |

## 3 — Packet reliability

200 state changes sent over 10 minutes (`openrestore`'s LIFX driver, or any
LIFX LAN protocol client, can generate this load).

- Drops observed: `___` / 200
- Audible/visible stutter: `___`

## 4 — Power-cycle behavior

Cut power to the bulb, restore it.

- [ ] Returns to last commanded state
- [ ] Returns to 100% white / factory default (bad — a power blip at 3am shouldn't blast the room)

## Measured `LightCapabilities` (feed these into `LifxLight`'s constructor overrides)

| Field | Spec default | Measured |
|---|---|---|
| `min_brightness` | 0.05 | `___` |
| `cct_range` | (1500, 9000) | `___` |

## Verdict

_(Ship it / reconsider / needs a firmware update, etc.)_
