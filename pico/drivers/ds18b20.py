"""
Bus layer for the DS18B20 temperature sensors on the 1-Wire line.

MicroPython ships the protocol itself (``onewire``) and the sensor decoding
(``ds18x20``) as frozen modules, so this file only adds what a data logger
needs on top: stable string IDs per sensor, the resolution written back after
every boot, and a conversion that does not block the sample loop for 750 ms.

Wiring: DQ to DS18B20_PIN_ID with a 4.7 kOhm pull-up to 3V3, VDD to 3V3, GND to
GND. Parasitic power (VDD tied to GND) is not supported here, it needs a strong
pull-up driven during the conversion.
"""

import time

import ds18x20
import onewire
from config import (
    DS18B20_CONVERSION_MS,
    DS18B20_PIN_ID,
    DS18B20_POWER_ON_VALUE,
    DS18B20_RESOLUTION_BITS,
)
from machine import Pin

# Family code in the first ROM byte. ds18x20.scan() also returns DS18S20 (0x10)
# and DS1822 (0x22), which decode differently and ignore the resolution
# register, so the bus is narrowed to the part this build is built around.
_FAMILY_DS18B20 = 0x28

# Configuration register: bits 6:5 hold the resolution, all other bits read as
# one. 9 bit is 0b00, 12 bit is 0b11.
_CONFIG_RESERVED = 0x1F

# Measuring range of the part, which the data spec also enforces on m.ds18b20.
# A reading outside it is a corrupted transfer, not a temperature.
_RANGE_MIN = -55.0
_RANGE_MAX = 125.0


class DS18B20:
    """
    All DS18B20 sensors found on one 1-Wire line.

    A conversion is broadcast to every sensor at once, so one instance covers
    the whole bus rather than a single sensor. Readings are keyed by the
    sensor's 64 bit ROM code rendered as hex, which is laser-etched and unique,
    so a record stays attributable after sensors are swapped or reordered.

    :ivar sensors: Hex ID of every sensor found, in bus scan order
    :type sensors: list
    """

    def __init__(
        self,
        pin_id: int = DS18B20_PIN_ID,
        resolution_bits: int = DS18B20_RESOLUTION_BITS,
    ) -> None:
        """
        Brings up the bus and configures every sensor on it.

        :param pin_id: GPIO number the data line is wired to
        :param resolution_bits: Conversion resolution, 9 to 12
        :return: None
        :raises ValueError: If the resolution is outside 9 to 12 bits
        """
        if resolution_bits not in DS18B20_CONVERSION_MS:
            raise ValueError("resolution must be 9, 10, 11 or 12 bits")

        self._bus = ds18x20.DS18X20(onewire.OneWire(Pin(pin_id)))
        self._resolution_bits = resolution_bits
        self._conversion_ms = DS18B20_CONVERSION_MS[resolution_bits]
        self._roms = []
        self._ready_at = None

        self.scan()

    # =================================================================
    # Bus discovery
    # =================================================================

    def scan(self) -> list:
        """
        Rescans the bus and reapplies the resolution to everything found.

        Call this after a sensor is added or replaced at runtime. An absent
        bus, a missing pull-up or a shorted line all surface as an empty list
        rather than an exception, so the caller sees one "no data" path.

        :return: Hex ID of every DS18B20 found
        :rtype: list
        """
        try:
            self._roms = [rom for rom in self._bus.scan() if rom[0] == _FAMILY_DS18B20]
        except onewire.OneWireError:
            self._roms = []

        for rom in self._roms:
            try:
                self._set_resolution(rom)
            except onewire.OneWireError:
                # The sensor answered the scan, so leave it on the bus and let
                # it read at whatever resolution it currently holds.
                pass

        return self.sensors

    @property
    def sensors(self) -> list:
        """
        Hex IDs of the sensors known from the last scan.

        :return: Hex ID of every sensor found, in bus scan order
        :rtype: list
        """
        return [self._rom_to_id(rom) for rom in self._roms]

    # =================================================================
    # Measurement
    # =================================================================

    def start_conversion(self) -> bool:
        """
        Broadcasts the convert command to every sensor on the bus.

        Returns immediately. The result is only valid once ``ready()`` turns
        true; reading earlier yields the previous conversion.

        :return: True if the command went out, False if the bus is empty or down
        :rtype: bool
        """
        if not self._roms:
            return False

        try:
            self._bus.convert_temp()
        except onewire.OneWireError:
            self._ready_at = None
            return False

        self._ready_at = time.ticks_add(time.ticks_ms(), self._conversion_ms)
        return True

    def ready(self) -> bool:
        """
        Whether the conversion started last has had time to finish.

        :return: True once the conversion time has elapsed
        :rtype: bool
        """
        if self._ready_at is None:
            return False
        return time.ticks_diff(self._ready_at, time.ticks_ms()) <= 0

    def read(self) -> dict:
        """
        Reads back the last conversion from every sensor.

        Does not wait: pair it with ``start_conversion()`` and ``ready()`` when
        the sample loop must stay responsive, or use ``measure()`` when it may
        block. A sensor that fails its CRC, drops off the bus or still holds its
        power-on default maps to None, so a partly broken bus still yields the
        readings it does have.

        :return: Temperature in °C per sensor hex ID, None where the read failed
        :rtype: dict
        """
        readings = {}

        for rom in self._roms:
            sensor_id = self._rom_to_id(rom)
            try:
                temperature = self._bus.read_temp(rom)
            except onewire.OneWireError:
                readings[sensor_id] = None
                continue

            if temperature == DS18B20_POWER_ON_VALUE:
                readings[sensor_id] = None
            else:
                readings[sensor_id] = temperature

        return readings

    def measure(self) -> dict:
        """
        Runs one conversion and returns its result.

        Blocks for the conversion time of the configured resolution, up to
        750 ms at 12 bit.

        :return: Temperature in °C per sensor hex ID, None where the read failed
        :rtype: dict
        """
        if not self.start_conversion():
            return {}

        time.sleep_ms(self._conversion_ms)
        return self.read()

    # =================================================================
    # Internals
    # =================================================================

    def _set_resolution(self, rom: bytearray) -> None:
        """
        Writes the resolution into one sensor's scratchpad.

        The alarm thresholds share the same write, and the sensor only accepts
        all three bytes at once, so they are read back and rewritten unchanged.
        The scratchpad is volatile, which is why this runs on every scan rather
        than once at commissioning.

        :param rom: ROM code of the sensor to configure
        :return: None
        :raises onewire.OneWireError: If the sensor does not answer or fails CRC
        """
        scratch = self._bus.read_scratch(rom)
        config = _CONFIG_RESERVED | ((self._resolution_bits - 9) << 5)

        if scratch[4] == config:
            return

        # Bytes 2 and 3 are TH and TL, kept as they are.
        self._bus.write_scratch(rom, bytes([scratch[2], scratch[3], config]))

    @staticmethod
    def _rom_to_id(rom: bytearray) -> str:
        """
        Renders a ROM code as the hex string used to key readings.

        :param rom: 8 byte ROM code as returned by the bus scan
        :return: Lower-case hex string without separators
        :rtype: str
        """
        return "".join("{:02x}".format(byte) for byte in rom)


def to_field(readings: dict) -> tuple:
    """
    Shapes one bus read into the data spec's m.ds18b20.

    The spec allows exactly one DS18B20 per device, keyed by the ROM ID that
    info reports as ds18b20.rom, so the map carries exactly one key. An empty
    bus is null rather than an empty map. With more than one sensor the
    reading cannot be attributed: the field is null as well, and the problem
    comes back for the caller to report as an err record.

    :param readings: Result of DS18B20.read() or measure()
    :return: (field, problem): the value for m.ds18b20, and an err reason or None
    :rtype: tuple
    """
    if not readings:
        return None, None
    if len(readings) > 1:
        return None, "{} DS18B20 on the bus, expected exactly one".format(len(readings))

    sensor_id, temperature = next(iter(readings.items()))
    if temperature is not None and not _RANGE_MIN <= temperature <= _RANGE_MAX:
        temperature = None
    return {sensor_id: temperature}, None


def self_test(pin_id: int = DS18B20_PIN_ID) -> None:
    """
    Reads every sensor on the bus a few times to prove the wiring works.

    Not run on import. Call it explicitly, or run this module directly.

    :param pin_id: GPIO number the data line is wired to
    :return: None
    """
    bus = DS18B20(pin_id)

    if not bus.sensors:
        print("no DS18B20 found: check the data pin and the 4.7k pull-up")
        return

    print("found sensors:", bus.sensors)

    for _ in range(5):
        for sensor_id, temperature in bus.measure().items():
            if temperature is None:
                print(f"{sensor_id}: read failed")
            else:
                print(f"{sensor_id}: {temperature:.2f} °C")
        print()
        time.sleep(1)


if __name__ == "__main__":
    self_test()
