"""
TCS3448 over a fake I2C register file: a chip that reset since its
configuration is caught by its SMUX mode and configured again; a reading is
latched to ASTATUS and stops the ALS engine; and the INT pin, where wired,
ends the wait for the data.
"""

import time
import types

import pytest
from drivers import tcs3448
from drivers.tcs3448 import TCS3448

REG_ENABLE = 0x80
REG_STATUS = 0x93
REG_STATUS_2 = 0x90
REG_ASTATUS = 0x94
REG_DATA0_L = 0x95
REG_CFG_0 = 0xBF
REG_PERS = 0xCF
REG_CFG_20 = 0xD6
REG_INTENAB = 0xF9
REG_CONTROL = 0xFA
REG_ID = 0x5A

SMUX_18 = 3
PON = 0x01
ALS_EN = 0x02
AVALID = 0x40
AINT = 0x08
ALS_IEN = 0x08

EXPOSURE_MS = 150.0


class FakeI2C:
    """
    The sensor's register file behind machine.I2C's writeto/readfrom.

    A one byte write sets the register pointer, a longer one writes from
    its first byte on; a read runs from the pointer. STATUS clears the bits
    a write sets, as the chip does. Reads of ASTATUS are counted and the
    data registers can be made to change under a read.
    """

    def __init__(self):
        self.registers = {REG_ID: 0x81}
        self.pointer = 0
        self.writes = []
        self.latch_reads = 0
        self.failing = False
        self.on_latch = None

    def writeto(self, addr, data):
        if self.failing:
            raise OSError(5)
        self.pointer = data[0]
        if len(data) > 1:
            self.writes.append(tuple(data))
            for offset, value in enumerate(data[1:]):
                reg = data[0] + offset
                if reg == REG_STATUS:
                    self.registers[reg] = self.registers.get(reg, 0) & ~value
                else:
                    self.registers[reg] = value

    def readfrom(self, addr, length):
        if self.failing:
            raise OSError(5)
        if self.pointer == REG_ASTATUS:
            self.latch_reads += 1
            if self.on_latch is not None:
                self.on_latch()
        out = bytes(self.registers.get(self.pointer + i, 0) for i in range(length))
        self.pointer += length
        return out

    def power_on_reset(self):
        self.registers = {REG_ID: 0x81}

    def load_channels(self, counts: list) -> None:
        """Puts 18 channel values into the data registers, in register order."""
        for index, value in enumerate(counts):
            self.registers[REG_DATA0_L + 2 * index] = value & 0xFF
            self.registers[REG_DATA0_L + 2 * index + 1] = value >> 8

    def enable_writes(self) -> list:
        return [w[1] for w in self.writes if w[0] == REG_ENABLE]


class FakeDevice(tcs3448._TCS3448Device):
    """
    The driver's device over the fake bus, with the vendored register logic
    the tests need written out here: the real library is deployed from its
    wheel and stubbed on the host, so only the firmware's own transport and
    latched read come from the driver.
    """

    def init(self, dev_config):
        if self._rtrobot_i2c_read(REG_ID, 1)[0] != 0x81:
            return False
        self.operate_mode = dev_config["operate_mode"]
        self.adc_time = dev_config["adc_time"]
        self.adc_step = dev_config["adc_step"]
        self.als_gain = dev_config["als_gain"]
        self.smux_mode = dev_config["smux_mode"]
        self._rtrobot_i2c_write([REG_CFG_20, self.smux_mode << 5])
        self.set_operate_mode()
        return True

    def set_als_gain(self):
        pass

    def set_als_integration(self):
        self.integration_time_ms = (
            (self.adc_time + 1) * (self.adc_step + 1) * 2.78 / 1000
        )

    def set_operate_mode(self):
        self._rtrobot_i2c_write([REG_ENABLE, self.operate_mode])

    def set_interrupt_mode(self, mode, status):
        value = self._rtrobot_i2c_read(REG_INTENAB, 1)[0]
        self._rtrobot_i2c_write([REG_INTENAB, value | (status << mode)])

    def get_status(self):
        status2 = self._rtrobot_i2c_read(REG_STATUS_2, 1)[0]
        return types.SimpleNamespace(
            als_measurement_valid=bool(status2 & AVALID),
            digital_saturation=bool(status2 & 0x10),
            analog_saturation=bool(status2 & 0x08),
        )

    def calculate_cct_lux(self, data):
        # Enough colour for a lit reading, none for a dark one.
        total = data.fz + data.fy + data.fxl
        data.x = data.y = data.z = float(total)
        data.cie_x = data.cie_y = 1 / 3 if total else 0.0
        data.lux = float(total)


class FakePin:
    """The INT line: a level the test sets, and the handler it fires."""

    def __init__(self, level=1):
        self.level = level
        self.handler = None
        self.trigger = None
        self.on_value = None

    def irq(self, handler, trigger):
        self.handler = handler
        self.trigger = trigger

    def value(self):
        if self.on_value is not None:
            self.on_value()
        return self.level

    def fall(self):
        self.level = 0
        self.handler(self)


def sensor_on(i2c: FakeI2C, pin: FakePin | None = None) -> TCS3448:
    sensor = TCS3448.__new__(TCS3448)
    sensor._device = FakeDevice(i2c)
    sensor.present = False
    sensor.resets = 0
    sensor.int_edges = 0
    sensor.int_timeouts = 0
    sensor._int_edge = False
    sensor._int = pin
    if pin is not None:
        pin.irq(sensor._on_int, 4)
    sensor.probe()
    return sensor


@pytest.fixture
def i2c():
    return FakeI2C()


# ---------------------------------------------------------------------
# Configuration and reset
# ---------------------------------------------------------------------


def test_configured_sensor_starts_and_stops_idle(i2c):
    sensor = sensor_on(i2c)
    assert sensor.present
    assert i2c.registers[REG_CFG_20] >> 5 == SMUX_18
    # Configured, then idle: the engine waits for start().
    assert i2c.registers[REG_ENABLE] == PON
    assert sensor.start(5, 29, 599)
    assert i2c.registers[REG_ENABLE] == PON | ALS_EN
    assert sensor.resets == 0


def test_reset_chip_is_reconfigured_and_the_capture_given_up(i2c):
    sensor = sensor_on(i2c)
    i2c.power_on_reset()
    assert not sensor.start(5, 29, 599)
    assert sensor.resets == 1
    assert sensor.present
    assert i2c.registers[REG_CFG_20] >> 5 == SMUX_18


def test_next_start_after_a_reset_goes_through(i2c):
    sensor = sensor_on(i2c)
    i2c.power_on_reset()
    sensor.start(5, 29, 599)
    assert sensor.start(5, 29, 599)
    assert sensor.resets == 1


def test_other_cfg20_bits_do_not_count_as_a_reset(i2c):
    sensor = sensor_on(i2c)
    i2c.registers[REG_CFG_20] |= 0x80 | 0x1F
    assert sensor.start(5, 29, 599)
    assert sensor.resets == 0


def test_bus_failure_on_the_check_marks_the_sensor_absent(i2c):
    sensor = sensor_on(i2c)
    i2c.failing = True
    assert not sensor.start(5, 29, 599)
    assert not sensor.present
    assert sensor.resets == 0


def test_without_the_pin_no_interrupt_is_enabled(i2c):
    sensor_on(i2c)
    assert REG_INTENAB not in i2c.registers
    assert REG_PERS not in i2c.registers


# ---------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------

# Register order of the 18 channel mode: cycle 1 FZ FY FXL NIR VIS (FD),
# cycle 2 F2 F3 F4 F6 VIS (FD), cycle 3 F1 F7 F8 F5 VIS (FD).
CHANNELS = [
    900,
    1000,
    1100,
    1200,
    1300,
    0,
    200,
    300,
    400,
    600,
    1301,
    0,
    100,
    700,
    800,
    500,
    1302,
    0,
]


def started_sensor(i2c, pin=None):
    sensor = sensor_on(i2c, pin)
    sensor.start(5, 29, 599)
    i2c.load_channels(CHANNELS)
    i2c.registers[REG_STATUS_2] = AVALID
    return sensor


def test_reading_maps_the_register_groups_to_channels(i2c):
    reading = started_sensor(i2c).measure()
    assert reading is not None
    assert reading["raw"] == {
        "f1": 100,
        "f2": 200,
        "f3": 300,
        "f4": 400,
        "f5": 500,
        "f6": 600,
        "f7": 700,
        "f8": 800,
        "fz": 900,
        "fy": 1000,
        "fxl": 1100,
        "nir": 1200,
        "vis": 1300,
        "vis_2": 1301,
        "vis_3": 1302,
    }
    assert reading["gain"] == 5 and reading["atime"] == 29 and reading["astep"] == 599


def test_reading_is_latched_to_astatus(i2c):
    sensor = started_sensor(i2c)
    # The data registers change the moment ASTATUS is read: a latched read
    # sees them as they were at that read, in one transaction.
    i2c.on_latch = lambda: i2c.load_channels([7] * 18)
    reading = sensor.measure()
    assert i2c.latch_reads == 1
    assert reading["raw"]["nir"] == 7
    assert reading["raw"]["f1"] == 7


def test_reading_stops_the_engine_and_releases_int(i2c):
    sensor = started_sensor(i2c)
    i2c.registers[REG_STATUS] = AINT
    sensor.measure()
    assert i2c.registers[REG_ENABLE] == PON
    assert i2c.registers[REG_STATUS] & AINT == 0
    # The next capture brings the engine back.
    sensor.start(5, 29, 599)
    assert i2c.registers[REG_ENABLE] == PON | ALS_EN


def test_not_ready_reads_nothing_and_keeps_the_engine_running(i2c):
    sensor = started_sensor(i2c)
    i2c.registers[REG_STATUS_2] = 0
    assert sensor.measure() is None
    assert i2c.latch_reads == 0
    assert i2c.registers[REG_ENABLE] == PON | ALS_EN


def test_saturation_of_the_latched_data_is_reported(i2c):
    sensor = started_sensor(i2c)
    i2c.registers[REG_ASTATUS] = 0x80 | 5
    assert sensor.measure()["sat"] is True


def test_dark_reading_has_no_colour(i2c):
    sensor = started_sensor(i2c)
    i2c.load_channels([0] * 18)
    reading = sensor.measure()
    assert reading["sat"] is False
    assert reading["cie_x"] is None and reading["cct"] is None
    assert reading["raw"]["nir"] == 0


# ---------------------------------------------------------------------
# Data ready
# ---------------------------------------------------------------------


def test_without_the_pin_the_wait_is_the_exposure(i2c, ticks):
    sensor = sensor_on(i2c)
    before = time.ticks_ms()
    assert sensor.wait_ready(EXPOSURE_MS, 100)
    assert time.ticks_diff(time.ticks_ms(), before) == int(EXPOSURE_MS)


def test_with_the_pin_the_interrupt_is_enabled_and_cleared_per_start(i2c):
    pin = FakePin()
    sensor = sensor_on(i2c, pin)
    assert i2c.registers[REG_PERS] == 0
    assert i2c.registers[REG_INTENAB] & ALS_IEN
    i2c.registers[REG_STATUS] = AINT
    sensor.start(5, 29, 599)
    assert i2c.registers[REG_STATUS] & AINT == 0


def test_edge_after_the_lead_ends_the_wait(i2c, ticks):
    pin = FakePin()
    sensor = sensor_on(i2c, pin)
    sensor.start(5, 29, 599)
    polls = []

    def fall_on_third_poll():
        polls.append(1)
        if len(polls) == 3:
            pin.fall()

    pin.on_value = fall_on_third_poll
    before = time.ticks_ms()
    assert sensor.wait_ready(EXPOSURE_MS, 100)
    waited = time.ticks_diff(time.ticks_ms(), before)
    assert int(EXPOSURE_MS) - tcs3448.INT_LEAD_MS <= waited < int(EXPOSURE_MS)
    assert sensor.int_edges == 1
    assert sensor.int_timeouts == 0


def test_edges_before_the_lead_do_not_count(i2c, ticks):
    pin = FakePin()
    sensor = sensor_on(i2c, pin)
    sensor.start(5, 29, 599)
    # A cycle's edge long before the data: the line went back high since.
    pin.fall()
    pin.level = 1
    assert not sensor.wait_ready(EXPOSURE_MS, 20)
    assert sensor.int_timeouts == 1
    assert sensor.int_edges == 1


def test_line_already_low_ends_the_wait_at_once(i2c, ticks):
    pin = FakePin(level=0)
    sensor = sensor_on(i2c, pin)
    sensor.start(5, 29, 599)
    before = time.ticks_ms()
    assert sensor.wait_ready(EXPOSURE_MS, 100)
    assert (
        time.ticks_diff(time.ticks_ms(), before)
        == int(EXPOSURE_MS) - tcs3448.INT_LEAD_MS
    )


def test_timeout_falls_back_to_polling(i2c, ticks):
    pin = FakePin()
    sensor = sensor_on(i2c, pin)
    sensor.start(5, 29, 599)
    before = time.ticks_ms()
    assert not sensor.wait_ready(EXPOSURE_MS, 30)
    assert time.ticks_diff(time.ticks_ms(), before) > int(EXPOSURE_MS) + 30
    assert sensor.int_timeouts == 1
    i2c.load_channels(CHANNELS)
    i2c.registers[REG_STATUS_2] = AVALID
    assert sensor.measure() is not None
