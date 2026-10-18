# Thesis-Firmware
Firmware for the PI-Pico 2W

## Layout

| Path | Content | On the device |
|---|---|---|
| `pico/` | Firmware, mirrored 1:1 onto the Pico (MicroPython Sources Root) | yes |
| `pico/drivers/` | Sensor and SD card drivers | yes |
| `pico/net/` | Wi-Fi and the MQTT layer | yes |
| `pico/lib/` | Vendored third-party libraries only, never edited | yes |
| `configs/devices/` | Per-device overrides, one file per Pico, copied to `/devices.py` | as `/devices.py` |
| `configs/secrets_example.json` | Format of `/secrets.json` | no |
| `tools/` | Host tools, e.g. `check_devices.py` | no |
| `tests/` | Host tests (`uv run pytest`) | no |
| `docs/` | Module documentation (German) | no |
| `vendor/` | Third-party packages for the host | no |
| `Thesis-Datenspec/` | Data specification, submodule | `datenspec_const.py` copy only |

The folder is `configs/`, not `config/`: a directory named `config` would
shadow `config.py`. On the device the filesystem comes before `.frozen` on
`sys.path`, so `devices.py` and `secrets.json` sit flat in its root; on the
host anything started from the repository root would import the directory.
