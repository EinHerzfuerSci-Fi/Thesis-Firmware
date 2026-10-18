"""
Driver for the DHT22 (AM2302) temperature and humidity sensor.

MicroPython ships the single-wire protocol as the frozen module ``dht``, so
this file only adds what a data logger needs on top: humidity as a fraction,
the 2 s the sensor needs between two reads, a failure the caller can report
once instead of a print per sample, and the shape of m.dht22.

Wiring: DATA to DHT22_PIN_ID with a 10 kOhm pull-up to 3V3 (breakout boards
usually carry it), VCC to 3V3, GND to GND.
"""

import gc
import time

import dht
import machine
from config import DHT22_MIN_INTERVAL_MS, DHT22_PIN_ID

# Measuring range of the part, which the data spec also enforces on m.dht22.
# A value outside it is a corrupted transfer, not a measurement.
_T_MIN = -40.0
_T_MAX = 80.0
_RH_MIN = 0.0
_RH_MAX = 1.0


class DHT22:
    """
    One DHT22 on its own data pin.

    :ivar problem: Why the last read failed, as err reason, or None
    :type problem: str | None
    :ivar errno: OSError code of the last failed read, 0 if it had none
    :type errno: int
    """

    def __init__(
        self,
        pin_id: int = DHT22_PIN_ID,
        min_interval_ms: int = DHT22_MIN_INTERVAL_MS,
    ) -> None:
        """
        Sets up the sensor on its pin. Nothing is read yet.

        :param pin_id: GPIO number the data line is wired to
        :param min_interval_ms: Shortest time between two reads of the sensor
        :return: None
        """
        self._sensor = dht.DHT22(machine.Pin(pin_id))
        self._min_interval_ms = min_interval_ms
        self._read_at = None
        self._last = (None, None)
        self.problem = None
        self.errno = 0

    @property
    def present(self) -> bool:
        """
        Whether the sensor answered its last read; info's sensors.dht22.

        :return: True once a read has succeeded and the latest did not fail
        :rtype: bool
        """
        return self._read_at is not None and self.problem is None

    def read(self) -> tuple:
        """
        Reads temperature and humidity, at most once per minimum interval.

        A call sooner than that returns the previous reading unchanged rather
        than asking the sensor, which would fail or repeat itself anyway.

        :return: (temperature in °C, humidity as fraction 0…1), both None if
            the sensor did not answer
        :rtype: tuple
        """
        now = time.ticks_ms()
        if (
            self._read_at is not None
            and time.ticks_diff(now, self._read_at) < self._min_interval_ms
        ):
            return self._last
        self._read_at = now

        try:
            gc.collect()  # needed
            self._sensor.measure()
            reading = (self._sensor.temperature(), self._sensor.humidity() / 100)
        except OSError as e:
            reading = (None, None)
            # ETIMEDOUT for no answer, EIO for a failed checksum.
            self.errno = e.args[0] if e.args and type(e.args[0]) is int else 0
            self.problem = "DHT22 read failed"
        else:
            self.errno = 0
            self.problem = None

        self._last = reading
        return reading


def _in_range(value, low: float, high: float):
    # NaN fails both comparisons and so lands on None as well.
    if value is None or not low <= value <= high:
        return None
    return value


def to_field(reading: tuple):
    """
    Shapes one sensor read into the data spec's m.dht22.

    Temperature and humidity come from one telegram with one checksum, so a
    failed read voids both: the group is null as a whole rather than a map of
    two nulls. A single value outside the sensor's range is nulled on its own.

    :param reading: (temperature in °C, humidity as fraction) from DHT22.read()
    :return: {"t": ..., "rh": ...} for m.dht22, or None if the sensor did not respond
    :rtype: dict | None
    """
    temperature, humidity = reading
    if temperature is None and humidity is None:
        return None
    return {
        "t": _in_range(temperature, _T_MIN, _T_MAX),
        "rh": _in_range(humidity, _RH_MIN, _RH_MAX),
    }
