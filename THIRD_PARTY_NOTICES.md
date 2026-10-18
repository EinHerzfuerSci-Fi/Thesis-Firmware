# Third-party notices

This project is licensed under the GNU General Public License, version 3 or
(at your option) any later version (`GPL-3.0-or-later`), see [LICENSE](LICENSE).
That covers the code written for this project. The components below are by
other authors and keep their own licenses. The full license texts sit next to
the code they apply to and must be kept with it.

| Component | Files | License | Full text | In firmware images |
|---|---|---|---|---|
| [micropython-lib](#micropython-lib-sdcard-and-umqttsimple): sdcard | `pico/lib/sdcard.py` | MIT | [`pico/lib/LICENSE-micropython-lib`](pico/lib/LICENSE-micropython-lib) | yes |
| [micropython-lib](#micropython-lib-sdcard-and-umqttsimple): umqtt.simple | `pico/lib/umqtt/simple.py` | MIT | [`pico/lib/LICENSE-micropython-lib`](pico/lib/LICENSE-micropython-lib) | yes |
| [RTrobot TCS3448](#rtrobot-tcs3448) | `pico/lib/rtrobot_tcs3448.py`, `vendor/rtrobot_tcs3448-0.1-py3-none-any.whl` | GPL-3.0-or-later with additional terms, see below | [`pico/lib/LICENSE-rtrobot-tcs3448`](pico/lib/LICENSE-rtrobot-tcs3448) | yes |
| [MicroPython](#micropython) | `vendor/micropython` (submodule, once added) | MIT, bundled libraries under their own | in the submodule | yes, the interpreter |
| [AHT20 driver](#aht20-driver) | `pico/lib/aht20_f_driver.py` | none stated | – | no |

`Thesis-Datenspec` and the generated copy `pico/datenspec_const.py` belong to
this project, not to a third party.

## micropython-lib: sdcard and umqtt.simple

Copyright (c) 2013, 2014 micropython-lib contributors. MIT License.

Neither module declares a license of its own, so both fall under the
micropython-lib repository default, the MIT License.

| Module | Source | Version | Commit | Retrieved | Changes |
|---|---|---|---|---|---|
| `sdcard.py` | [micropython-lib](https://github.com/micropython/micropython-lib/blob/master/micropython/drivers/storage/sdcard/sdcard.py) | 0.2.0 | `446038da9b03ad2aa67e256134937e19ff8d0a73` | 2026-08-09 | provenance header added, one line reformatted (the CMD58 call in `init_card_v2`) |
| `umqtt/simple.py` | [micropython-lib](https://github.com/micropython/micropython-lib/blob/master/micropython/umqtt.simple/umqtt/simple.py) | 1.8.1 | `a7fe5c39f39bb52ae3e520ab5c1554c62dcddc29` | 2026-10-18 | none |

Corrections live in subclasses in this project's code (`pico/drivers/sd.py`,
`pico/net/mqtt.py`), not in these files.

## RTrobot TCS3448

Copyright (c) 2012 - 2025 RTrobot Inc. Source: the wheel
`rtrobot_tcs3448-0.1-py3-none-any.whl` from [rtrobot.org](https://rtrobot.org),
kept unchanged in `vendor/`, SHA256
`7831a708da9a880627c44b1e0a196537ae15be47718a6f128641879f37237ffb`.

### License

The two statements that come with the code do not agree:

- The wheel's metadata declares `License-Expression: GPL-3.0-or-later`.
- The header of the source file states its own conditions and does not
  mention the GPL. They are reproduced in full in
  [`pico/lib/LICENSE-rtrobot-tcs3448`](pico/lib/LICENSE-rtrobot-tcs3448).

GPLv3 section 7 lists the kinds of additional terms a GPL work may carry.
Measured against it, the header's conditions are:

| Header condition | GPLv3 section 7 |
|---|---|
| Disclaimer of warranty and liability | permitted, 7(a) |
| 1. Keep the copyright notice and disclaimer on redistribution | permitted, 7(b) |
| 3., 4. Mark and document modifications in the modified files | permitted, 7(c) |
| 5. Do not use the authors' names to endorse derived products | permitted, 7(d) |
| 2. No commercial use without written permission | not permitted: a further restriction |

Until RTrobot clarifies which terms apply, this project follows both: the
code is used under the GPL, and every condition in the header, including the
restriction on commercial use, is kept. The restriction is not removed here.

### Modifications

The vendored file is `RTrobot_TCS3448/RTrobot_TCS3448.py` from the wheel,
renamed to `pico/lib/rtrobot_tcs3448.py`. Apart from the name it differs from
the original in one place, marked in the file itself:

- **2026-08-10, Julius Tim Welscheit:** `import fcntl` is wrapped in
  `try/except ImportError`. `fcntl` does not exist on MicroPython; the I2C
  transport that uses it is replaced by a subclass in
  `pico/drivers/tcs3448.py`.

Any further change has to be marked and documented the same way.

## MicroPython

Copyright (c) Damien P. George and contributors. MIT License; the exact
notice is in the submodule's `LICENSE`.

Only in firmware images built by `tools/build_fw.py`, where the interpreter
and the libraries it bundles for the rp2 port are linked in. Those libraries
are under their own licenses, which the submodule carries in its `LICENSE` and
under `lib/`. They have to be checked against GPL-3.0-or-later once the
submodule is added, in particular the Wi-Fi driver `lib/cyw43-driver`, which
has a license of its own.

## AHT20 driver

`pico/lib/aht20_f_driver.py`, by fredscave.com, version 1.00 (2024/11), written
for the micro:bit. The file states no license, so no rights to redistribute it
are granted. It is not imported by the firmware and not frozen into images,
but it is in this repository: unless its author grants a license, it has to
be removed before the repository or its history is published.

## Firmware images

A UF2 image contains this project's code and the components marked "yes"
above as compiled bytecode, which keeps no comments or file headers. Anyone
passing on an image must therefore pass on this file and the license texts it
names with it, and, as the image as a whole is a GPL work, offer the
corresponding source: this repository at the commit recorded in the image's
`.json` file.
