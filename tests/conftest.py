"""
Host-side test setup for the MicroPython modules under pico/.

The firmware imports hardware modules (machine, rp2, micropython, ...) at
module level, so stand-ins are installed into sys.modules before the first
pico import. They only have to satisfy import time and the few calls that
run during it; the tests never exercise hardware.
"""

import binascii
import sys
import time
import types
from pathlib import Path

import pytest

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
    # drivers.sd subclasses sdcard.SDCard at import time.
    _module("sdcard", SDCard=_Peripheral)


class FakeTicks:
    """
    MicroPython's millisecond tick counter, driven by the test.

    The counter wraps at 2**30 ms (about 12.4 days) like on the rp2 port,
    and ticks_diff gives the signed difference within half a period, so
    tests can cross the wrap without waiting for it.
    """

    PERIOD = 1 << 30
    MASK = PERIOD - 1
    HALF = PERIOD // 2

    def __init__(self):
        self.now = 0

    def advance(self, ms: int) -> None:
        self.now += ms

    def ticks_ms(self) -> int:
        return self.now & self.MASK

    @classmethod
    def ticks_diff(cls, new: int, old: int) -> int:
        return ((new - old + cls.HALF) & cls.MASK) - cls.HALF

    @classmethod
    def ticks_add(cls, ticks: int, delta: int) -> int:
        return (ticks + delta) & cls.MASK


clock = FakeTicks()


def _install_ticks() -> None:
    # CPython's time has no ticks_*; the firmware calls them as time.ticks_*.
    time.ticks_ms = clock.ticks_ms
    time.ticks_diff = FakeTicks.ticks_diff
    time.ticks_add = FakeTicks.ticks_add


@pytest.fixture(autouse=True)
def ticks():
    """The shared fake clock, reset to 0 for every test."""
    clock.now = 0
    return clock


_install_stubs()
_install_ticks()

# pico/lib is on sys.path on the Pico too; umqtt.simple is imported from there.
for path in (PICO_DIR / "lib", PICO_DIR, DATENSPEC_PICO_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
