# Thesis-Firmware
Firmware for the PI-Pico 2W

## Layout

| Path | Content | On the device |
|---|---|---|
| `pico/` | Firmware, mirrored 1:1 onto the Pico (MicroPython Sources Root) | yes |
| `pico/main.py` | One line, `import app`; the application is `pico/app.py` | yes |
| `pico/drivers/` | Sensor and SD card drivers | yes |
| `pico/net/` | Wi-Fi and the MQTT layer | yes |
| `pico/lib/` | Vendored third-party libraries only, never edited | yes |
| `configs/devices/` | Per-device overrides, one file per Pico, copied to `/devices.py` | as `/devices.py` |
| `configs/secrets_example.json` | Format of `/secrets.json` | no |
| `tools/` | Host tools: `prepare.py`, `build_fw.py`, `flash.py`, `check_devices.py` | no |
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

Building and flashing, for development and production: [docs/deploy.md](docs/deploy.md).

## License

Copyright (C) 2026 Julius Tim Welscheit

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version. See [LICENSE](LICENSE).

Vendored third-party code keeps its own license, listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
