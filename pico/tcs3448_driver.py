"""
Bus layer for the RTrobot TCS3448 spectral sensor on I2C.

The manufacturer ships a CPython library for Linux SBCs: it talks to the sensor
through /dev/i2c-N and ioctl(), neither of which exists on MicroPython. Only
those two primitives are platform bound though, and everything of value in that
library - the register map, the gain correction matrix, the XYZ conversion and
the CCT and lux maths - is plain Python that runs unchanged here.

So the vendored library in lib/rtrobot_tcs3448.py is left as RTrobot wrote it,
and the transport is replaced by subclassing, the same arrangement sd_driver.py
uses for the vendored SD card driver. The wheel itself cannot be installed:
MicroPython has no pip, and mip installs .py and .mpy packages, not wheels.

Wiring: VCC to 3V3, GND to GND, SDA to TCS3448_PIN_SDA, SCL to TCS3448_PIN_SCL.
The module carries the bus pull-ups, so no external resistors are needed.
"""

import time

import rtrobot_tcs3448  # type: ignore[import-not-found]
from config import (
    TCS3448_ADC_STEP,
    TCS3448_ADC_TIME,
    TCS3448_ALS_GAIN,
    TCS3448_I2C_ADDRESS,
    TCS3448_I2C_FREQ_HZ,
    TCS3448_I2C_ID,
    TCS3448_PIN_SCL,
    TCS3448_PIN_SDA,
    TCS3448_SMUX_MODE,
)
from machine import I2C, Pin

# Power the sensor and run the ALS engine. Flicker detection and the wait timer
# stay off; neither is needed for a logger sampling every few seconds.
_OPERATE_MODE = (
    rtrobot_tcs3448.TCS3448.OPERAT_MODE_PON | rtrobot_tcs3448.TCS3448.OPERAT_MODE_ALS_EN
)


class _TCS3448Device(rtrobot_tcs3448.TCS3448):
    """
    The vendored driver with its Linux transport swapped for machine.I2C.

    Overrides the constructor rather than extending it: the original opens two
    file handles on /dev/i2c-N and configures them with ioctl(), so it cannot be
    called at all here. The instance attributes it sets up are mirrored below,
    because the register logic inherited from it reads them.
    """

    def __init__(self, i2c: I2C, i2c_addr: int = TCS3448_I2C_ADDRESS) -> None:
        """
        Binds the driver to an already configured I2C bus.

        :param i2c: Bus the sensor is reachable on
        :param i2c_addr: I2C address of the sensor
        :return: None
        """
        self._i2c = i2c
        self._addr = i2c_addr

        # Mirrors the state the vendored __init__ sets up.
        self.operate_mode = 0
        self.wen_mode = False
        self.wait_time = 0
        self.adc_time = 0
        self.adc_step = 0
        self.flicker_time = 0
        self.flicker_gain = 0
        self.als_gain = 0
        self.smux_mode = self.AUTO_SMUX_MODE_6_CHAN
        self.adc_fullscale = 0
        self.integration_time_ms = 0.0
        self.als_gain_multiplier = 0.0

    def _rtrobot_i2c_read(self, reg, length=1):
        """
        Sets the register pointer, then reads back from it.

        Kept as two transactions rather than a repeated start, which is what the
        vendored driver does through /dev/i2c. Its 1 ms delay between the two is
        dropped: it paces a Linux ioctl path, and the sensor has no such
        requirement on the wire.

        :param reg: Register to point at, or None to keep the current pointer
        :param length: Number of bytes to read
        :return: The bytes read
        :rtype: bytes
        :raises OSError: If the sensor does not acknowledge
        """
        if reg is not None:
            self._i2c.writeto(self._addr, bytes([reg]))
        return self._i2c.readfrom(self._addr, length)

    def _rtrobot_i2c_write(self, send_data):
        """
        Writes a register address followed by its data bytes.

        :param send_data: Sequence starting with the register address
        :return: None
        :raises OSError: If the sensor does not acknowledge
        """
        self._i2c.writeto(self._addr, bytes(send_data))


class TCS3448:
    """
    The spectral sensor as the sampler sees it.

    Wraps the vendored register driver in the same shape the other sensors in
    this firmware have: construct once, call measure() per cycle, get a record
    fragment back or None when the sensor is not answering.

    :ivar present: Whether the sensor answered its ID check at construction
    :type present: bool
    """

    def __init__(self, i2c: I2C | None = None) -> None:
        """
        Brings up the bus and configures the sensor.

        A sensor that is absent or miswired leaves ``present`` False rather than
        raising, so a broken colour channel does not take the whole sampler
        down with it.

        :param i2c: Bus to use, or None to build one from the config
        :return: None
        """
        if i2c is None:
            i2c = I2C(
                TCS3448_I2C_ID,
                sda=Pin(TCS3448_PIN_SDA),
                scl=Pin(TCS3448_PIN_SCL),
                freq=TCS3448_I2C_FREQ_HZ,
            )

        self._device = _TCS3448Device(i2c)
        self.present = False

        try:
            self.present = self._device.init(
                {
                    "operate_mode": _OPERATE_MODE,
                    "adc_time": TCS3448_ADC_TIME,
                    "adc_step": TCS3448_ADC_STEP,
                    "als_gain": TCS3448_ALS_GAIN,
                    "smux_mode": TCS3448_SMUX_MODE,
                }
            )
        except OSError:
            self.present = False

    @property
    def integration_time_ms(self) -> float:
        """
        How long one measurement takes at the configured integration settings.

        :return: Integration time in milliseconds
        :rtype: float
        """
        return self._device.integration_time_ms

    def start(self, gain: int, atime: int, astep: int) -> bool:
        """
        Starts a fresh measurement with these settings.

        The ALS engine is disabled, gain and integration registers written,
        and the engine enabled again, which restarts the integration from
        zero. The LED gate's settle IRQ is the moment to call this; the
        result is valid after the exposure (integration time times the SMUX
        cycles) and measure() returns it.

        :param gain: Gain index 0 to 12
        :param atime: ATIME register value
        :param astep: ASTEP register value
        :return: True if the sensor took the settings, False if it is gone
        :rtype: bool
        """
        if not self.present:
            return False

        device = self._device
        try:
            device._rtrobot_i2c_write(
                [device.REG_ENABLE, rtrobot_tcs3448.TCS3448.OPERAT_MODE_PON]
            )
            device.als_gain = gain
            device.adc_time = atime
            device.adc_step = astep
            device.set_als_gain()
            device.set_als_integration()
            device.set_operate_mode()
        except OSError:
            self.present = False
            return False
        return True

    def measure(self) -> dict | None:
        """
        Reads one complete measurement and derives the colour metrics.

        Returns None while the sensor has no valid result yet, which is the
        normal answer for the first call after power-up and for any call that
        lands inside an integration cycle. Saturation is reported rather than
        hidden: a saturated reading is numerically fine but physically
        meaningless, and silently logging it would poison the series.

        :return: Colour metrics and raw channel counts, or None if not ready
        :rtype: dict | None
        """
        if not self.present:
            return None

        try:
            data = self._device.read_all_channels()
            if data is None:
                return None

            self._device.calculate_cct_lux(data)
            status = self._device.get_status()
        except OSError:
            self.present = False
            return None

        return {
            "lux": round(data.lux, 2),
            "cct": round(data.cct, 1),
            "cie_x": round(data.cie_x, 4),
            "cie_y": round(data.cie_y, 4),
            "sat": bool(status.digital_saturation or status.analog_saturation),
            "raw": {
                "f1": data.f1,
                "f2": data.f2,
                "f3": data.f3,
                "f4": data.f4,
                "f5": data.f5,
                "f6": data.f6,
                "f7": data.f7,
                "f8": data.f8,
                "fz": data.fz,
                "fy": data.fy,
                "fxl": data.fxl,
                "nir": data.nir,
                "vis": data.vis_1,
            },
        }


def bus_scan() -> list:
    """
    Lists every address answering on the sensor's I2C bus.

    The first thing to run when the sensor is not found: an empty list means the
    wiring or the power is wrong, while an address that is not 0x59 means the
    module is strapped to a different one.

    :return: Addresses found on the bus
    :rtype: list
    """
    i2c = I2C(
        TCS3448_I2C_ID,
        sda=Pin(TCS3448_PIN_SDA),
        scl=Pin(TCS3448_PIN_SCL),
        freq=TCS3448_I2C_FREQ_HZ,
    )
    return i2c.scan()


def self_test() -> None:
    """
    Scans the bus and reads the sensor a few times to prove the wiring works.

    Not run on import. Call it explicitly, or run this module directly.

    :return: None
    """
    print("addresses on the bus:", [hex(a) for a in bus_scan()])

    sensor = TCS3448()
    if not sensor.present:
        print("TCS3448 did not answer: check the address above and the wiring")
        return

    print("integration time: {:.1f} ms".format(sensor.integration_time_ms))

    for _ in range(5):
        reading = sensor.measure()
        if reading is None:
            print("not ready")
        else:
            print(
                "lux {lux:8.2f}   cct {cct:7.1f} K   x {cie_x:.4f} y {cie_y:.4f}"
                "   saturated {sat}".format(**reading)
            )
        time.sleep(1)


if __name__ == "__main__":
    self_test()
