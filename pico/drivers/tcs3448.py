"""
Bus layer for the RTrobot TCS3448 spectral sensor on I2C.

The manufacturer ships a CPython library for Linux SBCs: it talks to the sensor
through /dev/i2c-N and ioctl(), neither of which exists on MicroPython. Only
those two primitives are platform bound though, and everything of value in that
library - the register map, the gain correction matrix, the XYZ conversion and
the CCT and lux maths - is plain Python that runs unchanged here.

So the vendored library in lib/rtrobot_tcs3448.py is left as RTrobot wrote it,
and the transport is replaced by subclassing, the same arrangement drivers/sd.py
uses for the vendored SD card driver. The wheel itself cannot be installed:
MicroPython has no pip, and mip installs .py and .mpy packages, not wheels.

Wiring: VCC to 3V3, GND to GND, SDA to TCS3448_PIN_SDA, SCL to TCS3448_PIN_SCL.
The module carries the bus pull-ups, so no external resistors are needed.
Optionally the chip's INT pin to TCS3448_PIN_INT: open drain, active low,
pulled up by the Pico. With it wired the capture waits for the chip's own
data-ready edge instead of guessing when the exposure ends.

Reading: the chip runs its three SMUX cycles and goes on with a fourth
unless the ALS engine is stopped, overwriting the data registers group by
group. The datasheet (DS001121, 10.2.7) therefore latches all 36 data bytes
to a read of ASTATUS (0x94) and wants 0x94 to 0xB8 read in one go. The
vendored read_all_channels() skips that latch, so a read that lands on a
cycle boundary mixes stale and fresh channels or catches a group while it
is written. measure() reads latched, and stops the engine afterwards, so
the registers hold exactly the capture until start() begins the next one.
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
    TCS3448_PIN_INT,
    TCS3448_PIN_SCL,
    TCS3448_PIN_SDA,
    TCS3448_SMUX_CYCLES,
    TCS3448_SMUX_MODE,
)
from datenspec_const import (
    CH_F1,
    CH_F2,
    CH_F3,
    CH_F4,
    CH_F5,
    CH_F6,
    CH_F7,
    CH_F8,
    CH_FXL,
    CH_FY,
    CH_FZ,
    CH_NIR,
    CH_VIS,
    CH_VIS_2,
    CH_VIS_3,
    F_ASTEP,
    F_ATIME,
    F_CCT,
    F_CIE_X,
    F_CIE_Y,
    F_GAIN,
    F_LUX,
    F_RAW,
    F_SAT,
)
from machine import I2C, Pin

# MicroPython-only; CPython's typeshed, which mypy reads for time, lacks them.
_ticks_ms = time.ticks_ms  # type: ignore[attr-defined]
_ticks_add = time.ticks_add  # type: ignore[attr-defined]
_ticks_diff = time.ticks_diff  # type: ignore[attr-defined]
_sleep_ms = time.sleep_ms  # type: ignore[attr-defined]

# Power the sensor and run the ALS engine. Flicker detection and the wait timer
# stay off; neither is needed for a logger sampling every few seconds.
_POWER_ON = rtrobot_tcs3448.TCS3448.OPERAT_MODE_PON
_OPERATE_MODE = _POWER_ON | rtrobot_tcs3448.TCS3448.OPERAT_MODE_ALS_EN

# STATUS (0x93): AINT, the ALS interrupt, cleared by writing a 1 to it; the
# INT pin stays low until then. PERS (0xCF): APERS 0 makes every ALS cycle
# raise it, whatever the thresholds say, which turns INT into data ready.
_STATUS_AINT = 0x08
_APERS_EVERY_CYCLE = 0x00

# ASTATUS (0x94): bit 7 says the latched data saw analog or digital saturation.
_ASTATUS_SAT = 0x80

# How long before the nominal end of the exposure wait_ready() starts
# listening for the INT edge. Earlier edges belong to the SMUX cycles before
# the last one, if the chip raises one per cycle, and are ignored; the window
# is well inside one 50 ms cycle.
INT_LEAD_MS = 10


def _cct_from_chromaticity(cie_x: float, cie_y: float) -> float | None:
    """
    McCamy's approximation of the correlated colour temperature.

    The vendored calculate_cct_lux() feeds this same formula with the
    tristimulus values X and Y instead of the chromaticity coordinates x and
    y, so the colour temperature it writes into the data object is wrong, and
    a completely dark reading comes out at about 2000 K. The chromaticity it
    derives is correct, so the formula is re-evaluated here from that.

    :param cie_x: CIE 1931 chromaticity x
    :param cie_y: CIE 1931 chromaticity y
    :return: Colour temperature in kelvin, or None outside 1000 K to 20000 K
    :rtype: float | None
    """
    denominator = cie_y - 0.1858
    if abs(denominator) < 1e-9:
        return None
    n = (cie_x - 0.3320) / denominator
    cct = -449.0 * n**3 + 3525.0 * n**2 - 6823.3 * n + 5520.33
    if not 1000.0 <= cct <= 20000.0:
        return None
    return cct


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

    def read_latched(self) -> tuple:
        """
        Reads ASTATUS and the 36 data bytes it latches, in one transaction.

        The counterpart of the vendored read_all_channels(), which reads the
        data registers unlatched: here the read starts at ASTATUS (0x94),
        which latches the data to that read, and runs on to 0xB8, which the
        datasheet asks for so the 18 channels belong to one measurement.
        The channel order per SMUX cycle is the datasheet's (CFG20): FZ, FY,
        FXL, NIR, VIS; F2, F3, F4, F6, VIS; F1, F7, F8, F5, VIS. Register
        bank 0 must be selected, which get_status() leaves behind.

        :return: The ASTATUS byte and the channel data
        :rtype: tuple
        :raises OSError: If the sensor does not acknowledge
        """
        buf = self._rtrobot_i2c_read(self.REG_ASTATUS, 37)
        data = rtrobot_tcs3448.TCS3448Data()

        def channel(index: int) -> int:
            return buf[1 + 2 * index] | (buf[2 + 2 * index] << 8)

        data.fz, data.fy, data.fxl, data.nir, data.vis_1 = (
            channel(i) for i in range(0, 5)
        )
        if self.smux_mode in (self.AUTO_SMUX_MODE_12_CHAN, self.AUTO_SMUX_MODE_18_CHAN):
            data.f2, data.f3, data.f4, data.f6, data.vis_2 = (
                channel(i) for i in range(6, 11)
            )
        if self.smux_mode == self.AUTO_SMUX_MODE_18_CHAN:
            data.f1, data.f7, data.f8, data.f5, data.vis_3 = (
                channel(i) for i in range(12, 17)
            )
        return buf[0], data


class TCS3448:
    """
    The spectral sensor as the sampler sees it.

    Wraps the vendored register driver in the same shape the other sensors in
    this firmware have: construct once, call measure() per cycle, get a record
    fragment back or None when the sensor is not answering.

    :ivar present: Whether the sensor answered its ID check at construction
    :type present: bool
    :ivar resets: How often start() found the chip reset since boot
    :type resets: int
    :ivar int_edges: INT edges seen since boot; 0 without the pin wired
    :type int_edges: int
    :ivar int_timeouts: How often wait_ready() saw no edge and fell back to
        polling, since boot
    :type int_timeouts: int
    """

    def __init__(
        self, i2c: I2C | None = None, int_pin: int | None = TCS3448_PIN_INT
    ) -> None:
        """
        Brings up the bus and configures the sensor.

        A sensor that is absent or miswired leaves ``present`` False rather than
        raising, so a broken colour channel does not take the whole sampler
        down with it.

        :param i2c: Bus to use, or None to build one from the config
        :param int_pin: GPIO the chip's INT pin is wired to, or None for none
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
        self.resets = 0
        self.int_edges = 0
        self.int_timeouts = 0
        self._int_edge = False
        self._int = None
        if int_pin is not None:
            self._int = Pin(int_pin, Pin.IN, Pin.PULL_UP)
            self._int.irq(self._on_int, Pin.IRQ_FALLING)
        self.probe()

    def _on_int(self, _pin) -> None:
        """
        Runs as an IRQ on the falling edge of INT: data ready, or a cycle done.

        Only sets the flag; the I2C read belongs in the main loop.

        :param _pin: The pin, passed by MicroPython and unused
        :return: None
        """
        self._int_edge = True
        self.int_edges += 1

    def probe(self) -> bool:
        """
        Looks for the sensor and configures it from scratch.

        Runs at construction, and is for the sampler to call again whenever
        ``present`` is False: a sensor that was absent at boot, lost its bus in
        between or hit a transient I2C error is picked up again here, the same
        way DS18B20.scan() recovers its bus. The ID check fails on the first
        transaction of an empty bus, so calling this every cycle while the
        sensor is missing costs almost nothing.

        :return: Whether the sensor answered and took its configuration
        :rtype: bool
        """
        device = self._device
        try:
            self.present = device.init(
                {
                    "operate_mode": _OPERATE_MODE,
                    "adc_time": TCS3448_ADC_TIME,
                    "adc_step": TCS3448_ADC_STEP,
                    "als_gain": TCS3448_ALS_GAIN,
                    "smux_mode": TCS3448_SMUX_MODE,
                }
            )
            if self.present and self._int is not None:
                # Every ALS cycle raises AINT, so INT falls when data is
                # ready; start() clears it again before each capture.
                device._rtrobot_i2c_write([device.REG_PERS, _APERS_EVERY_CYCLE])
                device.set_interrupt_mode(
                    device.INTENAB_MODE_ALS_IEN, device.RTROBOT_ENABLE
                )
            if self.present:
                self._idle()
        except OSError:
            self.present = False
        return self.present

    def _idle(self) -> None:
        """
        Stops the ALS engine and releases the INT line.

        The chip keeps the power on and its configuration, and the data
        registers keep the last measurement; start() runs the next one.

        :return: None
        :raises OSError: If the sensor does not acknowledge
        """
        device = self._device
        device._rtrobot_i2c_write([device.REG_ENABLE, _POWER_ON])
        device._rtrobot_i2c_write([device.REG_STATUS, _STATUS_AINT])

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

        The ALS engine is idle since the last read (or disabled here, if the
        last capture was given up), gain and integration registers are
        written, the interrupt flag cleared, and the engine enabled, which
        starts the integration from zero. The LED gate's settle IRQ is the
        moment to call this; the result is valid after the exposure
        (integration time times the SMUX cycles), wait_ready() waits for it
        and measure() returns it.

        The SMUX mode is read back first. It is the one setting written only
        at configuration, so a chip that reset since (a dip on its supply)
        holds the power-on 6 channel mode while gain and integration are
        restored below: it would measure on and leave F1 to F8 at zero, with
        nothing on the bus to tell. A lost mode counts in ``resets``, the
        sensor is configured from scratch, and this capture is given up, as
        the reconfiguration takes milliseconds its timing does not allow for.

        :param gain: Gain index 0 to 12
        :param atime: ATIME register value
        :param astep: ASTEP register value
        :return: True if the sensor took the settings, False if it is gone
            or was found reset
        :rtype: bool
        """
        if not self.present:
            return False

        device = self._device
        try:
            if not self._smux_intact():
                self.resets += 1
                self.probe()
                return False
            device._rtrobot_i2c_write([device.REG_ENABLE, _POWER_ON])
            device.als_gain = gain
            device.adc_time = atime
            device.adc_step = astep
            device.set_als_gain()
            device.set_als_integration()
            device._rtrobot_i2c_write([device.REG_STATUS, _STATUS_AINT])
            self._int_edge = False
            device.set_operate_mode()
        except OSError:
            self.present = False
            return False
        return True

    def wait_ready(self, exposure_ms: float, timeout_ms: int) -> bool:
        """
        Waits for the measurement started by start() to be about done.

        Without the INT pin this is the exposure, slept out; measure() then
        polls AVALID. With it, the wait sleeps to INT_LEAD_MS before the
        nominal end of the exposure and then listens for the chip's edge,
        which marks the end of an ALS cycle: the last one of the measurement
        if the chip raises one per measurement, and if it raises one per
        SMUX cycle the line is already low from the earlier cycles and the
        wait ends at once, which leaves measure() polling AVALID from just
        before the exposure ends, as the datasheet leaves open which of the
        two it is. Either way the read never starts before the data is
        complete, and never later than it has to.

        :param exposure_ms: The capture's exposure
        :param timeout_ms: Longest wait for the edge beyond the exposure
        :return: True once ready or without the pin, False when no edge
            came in time, which counts in ``int_timeouts``; measure() is
            still worth polling then
        :rtype: bool
        """
        exposure = int(exposure_ms)
        if self._int is None:
            _sleep_ms(exposure)
            return True

        lead = min(INT_LEAD_MS, exposure)
        _sleep_ms(exposure - lead)
        # Edges before now are earlier cycles'; the level catches one that
        # landed between the sleep and this line.
        self._int_edge = False
        deadline = _ticks_add(_ticks_ms(), lead + timeout_ms)
        while not self._int_edge and self._int.value():
            if _ticks_diff(_ticks_ms(), deadline) > 0:
                self.int_timeouts += 1
                return False
            _sleep_ms(1)
        return True

    def _smux_intact(self) -> bool:
        """
        Whether the chip still runs the SMUX mode it was configured with.

        :return: True if CFG20's auto_smux bits match the configured mode
        :rtype: bool
        :raises OSError: If the sensor does not acknowledge
        """
        device = self._device
        cfg_20 = device._rtrobot_i2c_read(device.REG_CFG_20, 1)[0]
        return (cfg_20 >> 5) & 0x03 == device.smux_mode

    def measure(self) -> dict | None:
        """
        Reads one complete measurement and derives the colour metrics.

        Returns the sensor's share of a Datenspec ``TcsCapture``: the raw
        counts, the integration settings they were taken with, the saturation
        flag and the derived colour metrics. ``ill``, ``led`` and ``dt`` are
        not known here; the capture sequencer that drives the LEDs adds them.

        Returns None while the sensor has no valid result yet, which is the
        normal answer for the first call after start(). The status word is
        read before the data, and the data latched to its ASTATUS read, so
        the saturation flags and the 18 channels belong to one measurement.
        Once read, the ALS engine is stopped: the chip would otherwise run on
        and overwrite the registers group by group, and the next start()
        brings it back.

        Saturation is reported rather than hidden: a saturated reading is
        numerically fine but physically meaningless, and silently logging it
        would poison the series. The chromaticity of a completely dark reading
        and a colour temperature outside the range the approximation covers
        are reported as None, so neither is logged as a measurement.

        :return: Sensor fields of one capture, or None if not ready
        :rtype: dict | None
        """
        if not self.present:
            return None

        device = self._device
        try:
            status = device.get_status()
            if not status.als_measurement_valid:
                return None

            astatus, data = device.read_latched()
            self._idle()
            device.calculate_cct_lux(data)
        except OSError:
            self.present = False
            return None

        twelve_or_more = device.smux_mode in (
            device.AUTO_SMUX_MODE_12_CHAN,
            device.AUTO_SMUX_MODE_18_CHAN,
        )
        eighteen = device.smux_mode == device.AUTO_SMUX_MODE_18_CHAN
        has_colour = (data.x + data.y + data.z) > 0
        cct = _cct_from_chromaticity(data.cie_x, data.cie_y) if has_colour else None
        saturated = bool(
            status.digital_saturation
            or status.analog_saturation
            or astatus & _ASTATUS_SAT
        )

        return {
            F_GAIN: device.als_gain,
            F_ATIME: device.adc_time,
            F_ASTEP: device.adc_step,
            F_SAT: saturated,
            F_LUX: round(data.lux, 2),
            F_CCT: round(cct, 1) if cct is not None else None,
            F_CIE_X: round(data.cie_x, 4) if has_colour else None,
            F_CIE_Y: round(data.cie_y, 4) if has_colour else None,
            F_RAW: {
                CH_F1: data.f1,
                CH_F2: data.f2,
                CH_F3: data.f3,
                CH_F4: data.f4,
                CH_F5: data.f5,
                CH_F6: data.f6,
                CH_F7: data.f7,
                CH_F8: data.f8,
                CH_FZ: data.fz,
                CH_FY: data.fy,
                CH_FXL: data.fxl,
                CH_NIR: data.nir,
                CH_VIS: data.vis_1,
                # VIS from the second and third SMUX cycle: only measured in
                # the 12 and 18 channel modes, null otherwise per the spec.
                CH_VIS_2: data.vis_2 if twelve_or_more else None,
                CH_VIS_3: data.vis_3 if eighteen else None,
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
    exposure = sensor.integration_time_ms * TCS3448_SMUX_CYCLES[TCS3448_SMUX_MODE]
    print("INT pin:", "none" if sensor._int is None else TCS3448_PIN_INT)

    for _ in range(5):
        if not sensor.start(TCS3448_ALS_GAIN, TCS3448_ADC_TIME, TCS3448_ADC_STEP):
            print("did not start")
            break
        started = _ticks_ms()
        ready = sensor.wait_ready(exposure, 100)
        reading = sensor.measure()
        if reading is None:
            print("not ready")
        else:
            print(
                "lux {:8.2f}   cct {} K   x {} y {}   saturated {}   "
                "ready after {} ms (INT edge: {}, edges so far {})".format(
                    reading[F_LUX],
                    reading[F_CCT],
                    reading[F_CIE_X],
                    reading[F_CIE_Y],
                    reading[F_SAT],
                    _ticks_diff(_ticks_ms(), started),
                    ready,
                    sensor.int_edges,
                )
            )
        time.sleep(1)


if __name__ == "__main__":
    self_test()
