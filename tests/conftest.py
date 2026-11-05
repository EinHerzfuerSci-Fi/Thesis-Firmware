"""
Host-side test setup for the MicroPython modules under pico/.

The firmware imports hardware modules (machine, rp2, micropython, ...) at
module level, so stand-ins are installed into sys.modules before the first
pico import. They only have to satisfy import time and the few calls that
run during it; the tests never exercise hardware.
"""

import binascii
import importlib.abc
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
    IRQ_FALLING = 4
    IRQ_RISING = 8

    def __init__(self, *args, **kwargs):
        pass

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class _Memory:
    """machine.mem32: a register file that reads back what was written."""

    def __init__(self):
        self.words = {}

    def __getitem__(self, addr):
        return self.words.get(addr, 0)

    def __setitem__(self, addr, value):
        self.words[addr] = value


class _Pio(_Peripheral):
    """rp2.PIO: the constants the asm_pio decorator arguments name."""

    IN_LOW = 0
    IN_HIGH = 1
    OUT_LOW = 2
    OUT_HIGH = 3
    SHIFT_LEFT = 0
    SHIFT_RIGHT = 1
    JOIN_NONE = 0
    JOIN_TX = 1
    JOIN_RX = 2


class _TcsData:
    """rtrobot_tcs3448.TCS3448Data: the channel and colour fields, zeroed."""

    def __init__(self):
        for name in (
            "f1",
            "f2",
            "f3",
            "f4",
            "f5",
            "f6",
            "f7",
            "f8",
            "fz",
            "fy",
            "fxl",
            "nir",
            "vis_1",
            "vis_2",
            "vis_3",
        ):
            setattr(self, name, 0)
        self.x = self.y = self.z = 0.0
        self.cie_x = self.cie_y = self.lux = self.cct = 0.0


def _install_stubs() -> None:
    _module(
        "micropython",
        const=lambda x: x,
        alloc_emergency_exception_buf=lambda size: None,
    )
    _module(
        "machine",
        ADC=_Peripheral,
        I2C=_Peripheral,
        SPI=_Peripheral,
        Pin=_Peripheral,
        mem32=_Memory(),
        WDT=_Peripheral,
        reset=lambda: None,
        unique_id=lambda: b"\xe6\x61\x41\x04\x03\x2b\x5a\x2c",
    )
    # The decorator must leave the program body uncalled: its names (pull,
    # out, jmp, ...) only exist inside the real assembler.
    _module(
        "rp2",
        asm_pio=lambda **kwargs: lambda program: program,
        PIO=_Pio,
        StateMachine=_Peripheral,
        bootsel_button=lambda: 0,
    )
    # The vendored TCS3448 library is deployed from the wheel, not tracked;
    # drivers.tcs3448 reads two of its class constants at import time.
    _module(
        "rtrobot_tcs3448",
        TCS3448=type(
            "TCS3448",
            (),
            {
                "OPERAT_MODE_PON": 1,
                "OPERAT_MODE_ALS_EN": 2,
                "REG_ENABLE": 0x80,
                "REG_STATUS": 0x93,
                "REG_ASTATUS": 0x94,
                "REG_CFG_20": 0xD6,
                "REG_PERS": 0xCF,
                "RTROBOT_ENABLE": 1,
                "RTROBOT_DISABLE": 0,
                "INTENAB_MODE_ALS_IEN": 3,
                "AUTO_SMUX_MODE_6_CHAN": 0,
                "AUTO_SMUX_MODE_12_CHAN": 2,
                "AUTO_SMUX_MODE_18_CHAN": 3,
            },
        ),
        TCS3448Data=_TcsData,
    )
    _module("ubinascii", hexlify=binascii.hexlify)
    _module(
        "vfs",
        VfsFat=_Peripheral,
        mount=lambda *a, **k: None,
        umount=lambda *a, **k: None,
    )
    # drivers.sd subclasses sdcard.SDCard at import time.
    _module("sdcard", SDCard=_Peripheral)
    # drivers.ds18b20 catches onewire.OneWireError, so it has to be a class.
    _module(
        "onewire",
        OneWire=_Peripheral,
        OneWireError=type("OneWireError", (Exception,), {}),
    )
    _module("ds18x20", DS18X20=_Peripheral)
    _module("dht", DHT22=_Peripheral)
    # net.wifi reads the status constants; the tests bring their own WLAN.
    _module(
        "network",
        STA_IF=0,
        STAT_IDLE=0,
        STAT_CONNECTING=1,
        STAT_GOT_IP=3,
        STAT_CONNECT_FAIL=-1,
        STAT_NO_AP_FOUND=-2,
        STAT_WRONG_PASSWORD=-3,
        WLAN=_Peripheral,
    )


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
    # sleep_ms advances the fake clock instead of waiting, so a wait loop
    # in the firmware runs to its deadline in no time.
    time.sleep_ms = clock.advance


@pytest.fixture(autouse=True)
def ticks():
    """The shared fake clock, reset to 0 for every test."""
    clock.now = 0
    return clock


class _NoLocalDevices(importlib.abc.MetaPathFinder):
    """
    Keeps a local pico/devices.py out of the tests.

    devices.py overrides config.py per device and is ignored by git, so a
    developer's copy would make the results depend on the board they last
    configured. A finder rather than sys.modules["devices"] = None, because
    config.py drops the entry from sys.modules after reading it. Stubs a test
    puts into sys.modules still win: Python looks there before any finder.
    """

    def find_spec(self, name, path=None, target=None):
        if name == "devices":
            raise ModuleNotFoundError("tests run on config.py's defaults", name=name)
        return None


_install_stubs()
_install_ticks()
sys.meta_path.insert(0, _NoLocalDevices())

# pico/lib is on sys.path on the Pico too; umqtt.simple is imported from there.
for path in (PICO_DIR / "lib", PICO_DIR, DATENSPEC_PICO_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
