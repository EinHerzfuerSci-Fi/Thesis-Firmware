# Thesis-Firmware
Firmware for the Raspberry Pi Pico 2 W measuring station of the thesis.

The device measures continuously, writes every record to its microSD card
as JSON Lines, publishes the same bytes over MQTT on `thesis/{dev}/...`, and
runs measurement runs on command from the laptop. Records follow the data
specification in [`Thesis-Datenspec/`](Thesis-Datenspec) (schema v3). Card,
Wi-Fi, broker and power can fail without losing data within the buffer
limits.

## Contents

- [Hardware](#hardware)
- [Wiring](#wiring)
- [Getting it onto a device](#getting-it-onto-a-device)
- [Configuration](#configuration)
- [Operation](#operation)
- [Development](#development)
- [Layout](#layout)
- [Documentation](#documentation)
- [License](#license)

## Hardware

| Part | Purpose | Interface |
|---|---|---|
| Raspberry Pi Pico 2 W (RP2350, CYW43439) | controller, Wi-Fi | – |
| ams TCS3448 module (RTrobot) | 14-channel spectral sensor | I2C0, address `0x59` |
| DS18B20 | water temperature, one per device | 1-Wire |
| DHT22 | air temperature and humidity, drives the alerts | single wire |
| NIR LED, 860 nm, 5 mm | illumination `nir` | GPIO through a low-side MOSFET |
| blue LED, 5 mm | illumination `blue` | GPIO through a low-side MOSFET |
| white LED, 3 W, with a PT4115 class constant current driver | illumination `vis` | GPIO to the driver's PWM input |
| microSD breakout | record log | SPI1 |

## Wiring

Pins are GPIO numbers (GPxx on the pinout), not physical pin numbers. These
are the defaults in [`pico/config.py`](pico/config.py); the ones marked
*per device* can be changed in `configs/devices/<name>.py`.

| Signal | GPIO | Notes |
|---|---|---|
| DS18B20 data | 0 | external 4.7 kΩ pull-up to 3V3, the internal one is too weak; *per device* |
| TCS3448 SDA | 4 | I2C0, fixed pair; the module has its own pull-ups; *per device* |
| TCS3448 SCL | 5 | |
| TCS3448 INT | – | optional, `TCS3448_PIN_INT`; open drain, active low, internal pull-up; data-ready edge for the capture; *per device* |
| SD SCK | 10 | SPI1, has to be an SPI1 pin; *per device* |
| SD MOSI | 11 | |
| SD MISO | 12 | |
| SD CS | 13 | any GPIO |
| LED blue | 15 | logic level to the MOSFET gate; *per device* |
| LED nir | 16 | MOSFET, or directly on the pin with 150 Ω while the stage is not built; *per device* |
| LED vis | 18 | PWM input of the constant current driver, which has its own supply; *per device* |
| DHT22 data | 21 | *per device* |

The LED pins are driven at 12 mA and are low whenever no capture runs; the
supervisor pulls them low first thing at boot. The PWM frequency (10 kHz by
default) is in the run profile; the LED stages have to follow it. Details:
[docs/leds.md](docs/leds.md).

## Getting it onto a device

Two ways, both described in [docs/deploy.md](docs/deploy.md):

- **Development:** stock MicroPython image, the files from `pico/` uploaded
  by the PyCharm MicroPython plugin. Before every upload:

  ```bash
  uv run python tools/prepare.py
  ```

  It writes `pico/version.py` from `git describe` and checks that
  `pico/datenspec_const.py` matches the submodule. Set `WATCHDOG_MS = 0` in
  the board's `devices.py`, or the watchdog resets it during an upload.

- **Production:** one image per commit with everything frozen in, then
  flashed together with the device's overrides and secrets:

  ```bash
  uv run python tools/build_fw.py
  ```

  ```bash
  uv run python tools/flash.py --device <name> --secrets <path>
  ```

  A release is a tag: on `v1.0.0` the records carry `fw` `1.0.0+<hash>`.

## Configuration

Three sources, read once at boot:

| Where | What | Versioned |
|---|---|---|
| [`pico/config.py`](pico/config.py) | every default, frozen into the image | yes |
| `/devices.py` from `configs/devices/<name>.py` | per-device overrides, literal assignments only, checked by `tools/check_devices.py` | yes |
| `/secrets.json` | networks, MQTT password, server addresses | no |

`secrets.json` has the format of
[`configs/secrets_example.json`](configs/secrets_example.json):

| Key | Meaning |
|---|---|
| `wifi` | known networks, each `ssid`, `password` and optionally `broker`, `ntp`, `ifconfig` |
| `wifi[].broker` | broker on that network; `null` discovers it on the subnet (meant for a phone hotspot) |
| `mqtt_broker` | broker for a network entry without `broker`; an IP address |
| `mqtt_password` | the device's MQTT password; client ID and user name are the device ID |
| `ntp_server` | NTP server for a network entry without `ntp`; an IP address |
| `device_name` | display name only, defaults to `pie-pico-<last 8 ID digits>` |

The device ID `dev` is the chip's unique ID as 16 hex digits. It addresses
the device in every topic. Print it with `mpremote run tools/get_device_id.py`.

## Operation

### Boot

1. The supervisor pulls the LED pins low and waits one second for BOOTSEL.
   Pressed: safe mode, nothing starts and the REPL is free.
2. The boot counter on flash is incremented, the card is mounted, Wi-Fi
   joins the strongest known network, the uplink connects, NTP gets a
   moment for its first sync.
3. One `info` record (retained) describes the device, its sensors, LEDs,
   profiles and card. Then the loop starts, and with it the watchdog.

Nothing that fails at boot stays failed. Every cycle, Wi-Fi, MQTT and the
card each get one short step back towards connected, each with its own
backoff, so a missing card or network costs no sample.

### Outside a run

The DHT22 is read every `SAMPLE_INTERVAL` (5 s) for the alerts
`temp_high`, `temp_low` and `humidity_high`, retained on
`thesis/{dev}/alert/{alarm_id}` and sent on transitions only. A `tele`
record goes out every 60 s: memory, CPU temperature, Wi-Fi, MQTT, card,
buffer and NTP state.

### Runs

A run starts and stops only on a `cmd` from the laptop, on
`thesis/{dev}/cmd` or `thesis/all/cmd`, QoS 1, in the format of
`Thesis-Datenspec/examples/valid/cmd.jsonl`:

```json
{"v":2,"k":"cmd","id":"<uuid>","act":"start","dur":3600,"session":"<uuid>","profile":"standard","run":null,"ts":1759140059.4}
```

Every cmd is answered on `thesis/{dev}/cmd/ack` with `ok`, `rejected` or
`error`. A start while a run is active, or a stop for another run, is
rejected; a cmd delivered twice is answered twice with the same ack but
runs once. `dur` `null` runs until stopped.

A run writes a `run` record at start and end (`reason` `duration`,
`manual` or `error`) and one `data` record per cycle with all three
sensors. The profile named in the cmd sets the interval, the LED sequence,
the PWM duty and the gain strategy; the profiles are frozen into the image
in [`pico/profiles.py`](pico/profiles.py):

| Profile | Use |
|---|---|
| `standard` | default: dark, nir, blue, vis at full duty, fixed gain |
| `dimmed` | PWM check: nir and blue at 0.5, vis at 0.2 |
| `agc_ams`, `agc_dark` | the gain strategies compared in the thesis, see [docs/gain.md](docs/gain.md) |
| `test_dark` | stray light only, every LED off |
| `test_blue`, `test_nir` | single-LED tests; the LED stays on between cycles (`steady`), off only for the dark capture |

### Topics

All on `thesis/{dev}/`, QoS 1: `data`, `tele`, `err`, `log`, `run`,
`cmd/ack`, and retained `info`, `alert/{alarm_id}` and `status`
(`online`, or `offline` as the last will). The full table is in
[docs/mqtt.md](docs/mqtt.md#topics).

### When something fails

| Failure | Behaviour |
|---|---|
| Broker down | records still go to the card; reconnect with backoff 5 s to 300 s |
| Wi-Fi down | 10 s for the driver to rejoin, then rounds over the known networks, backoff 10 s to 300 s |
| Card out | records go to a 128 kB ring in flash (survives a reboot), RAM as fallback; remount every 10 s to 300 s, then replayed in order |
| Power cut | the card log loses at most the unflushed records (4 when offline, 10 when online); a cut line is repaired at the next mount |
| Exception in a cycle | `err` record, run ended with `reason` `error`, the loop goes on |
| Exception escaping the loop | `err`, run end, card closed; the supervisor resets the board after 30 s |
| Hang | the hardware watchdog resets after 8 s |

## Development

```bash
uv sync
```

```bash
uv run pytest
```

```bash
uv run ruff check .
```

The host tests run the firmware modules under CPython with stand-ins for
`machine`, `rp2`, `network` and friends (see [`tests/conftest.py`](tests/conftest.py)),
a fake card and a fake broker, and check every record against
`parse_record` from the data specification. The data specification is a
submodule: `git submodule update --init`.

## Layout

| Path | Content | On the device |
|---|---|---|
| `pico/` | Firmware, mirrored 1:1 onto the Pico (MicroPython Sources Root) | yes |
| `pico/main.py` | Boot entry: `supervisor.main()`; the application is `pico/app.py` | yes |
| `pico/drivers/` | Sensor, LED and SD card drivers | yes |
| `pico/net/` | Wi-Fi, MQTT and NTP | yes |
| `pico/lib/` | Vendored third-party libraries only, never edited | yes |
| `configs/devices/` | Per-device overrides, one file per Pico, copied to `/devices.py` | as `/devices.py` |
| `configs/secrets_example.json` | Format of `/secrets.json` | no |
| `tools/` | Host tools: `prepare.py`, `build_fw.py`, `flash.py`, `check_devices.py`, `get_device_id.py`, `profiles_tex.py` (run profiles as LaTeX tables for the thesis) | no |
| `latex/` | Generated LaTeX for the thesis appendix (`messprofile.tex`) | no |
| `boards/THESIS_PICO2_W/` | Production board: stock Pico 2 W with double floats | in the image |
| `manifest.py` | What the production image freezes | in the image |
| `build/` | Built images with their records, not versioned | no |
| `tests/` | Host tests (`uv run pytest`) | no |
| `docs/` | Module documentation (German) | no |
| `vendor/` | Third-party packages for the host | no |
| `Thesis-Datenspec/` | Data specification, submodule | `datenspec_const.py` copy only |

The folder is `configs/`, not `config/`: a directory named `config` would
shadow `config.py`. On the device the filesystem comes before `.frozen` on
`sys.path`, so `devices.py` and `secrets.json` sit flat in its root; on the
host anything started from the repository root would import the directory.

## Documentation

German, per module:

- [docs/release.md](docs/release.md): building a version, step by step, from tag to device
- [docs/deploy.md](docs/deploy.md): build, flash, safe mode and watchdog
- [docs/mqtt.md](docs/mqtt.md): uplink, topics, commands, backoff
- [docs/storage.md](docs/storage.md): card log, flash and RAM buffers, rotation
- [docs/leds.md](docs/leds.md): LED hardware, PIO program, profiles, capture cycle
- [docs/gain.md](docs/gain.md): the three gain strategies of the TCS3448

## License

Copyright (C) 2026 Julius Tim Welscheit

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version. See [LICENSE](LICENSE).

Vendored third-party code keeps its own license, listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
