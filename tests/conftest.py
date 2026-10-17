"""
Host-side test setup for the MicroPython modules under pico/.

The firmware imports hardware modules (machine, rp2, micropython, ...) at
module level, so stand-ins are installed into sys.modules before the first
pico import. They only have to satisfy import time and the few calls that
run during it; the tests never exercise hardware.
"""

import binascii
import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PICO_DIR = REPO_ROOT / "pico"
DATENSPEC_PICO_DIR = REPO_ROOT / "Thesis-Datenspec" / "pico"


def _module(name: str, **attrs) -> types.ModuleType:
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    return mod


class _Peripheral:
    """Accepts any constructor arguments and ignores every call."""

    OUT = 0
    IN = 1
    PULL_UP = 2

    def __init__(self, *args, **kwargs):
        pass

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


def _install_stubs() -> None:
    _module("micropython", const=lambda x: x)
    _module(
        "machine",
        ADC=_Peripheral,
        I2C=_Peripheral,
        SPI=_Peripheral,
        Pin=_Peripheral,
        unique_id=lambda: b"\xe6\x61\x41\x04\x03\x2b\x5a\x2c",
    )
    _module("rp2")
    _module("ubinascii", hexlify=binascii.hexlify)
    _module(
        "vfs",
        VfsFat=_Peripheral,
        mount=lambda *a, **k: None,
        umount=lambda *a, **k: None,
    )
    # sd_driver subclasses sdcard.SDCard at import time.
    _module("sdcard", SDCard=_Peripheral)


_install_stubs()

for path in (PICO_DIR, DATENSPEC_PICO_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
