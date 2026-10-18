"""
m.dht22: how one sensor read becomes the field the data spec accepts.
"""

import json
import math
from pathlib import Path

import pytest
from datenspec.models import parse_record
from drivers.dht22 import DHT22, to_field

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_EXAMPLE = json.loads(
    (REPO_ROOT / "Thesis-Datenspec" / "examples" / "valid" / "data.jsonl")
    .read_text()
    .splitlines()[0]
)


def test_reading_is_a_group_of_t_and_rh():
    assert to_field((21.5, 0.45)) == {"t": 21.5, "rh": 0.45}


def test_failed_read_is_null_as_a_whole():
    assert to_field((None, None)) is None


@pytest.mark.parametrize("temperature", [-40.1, 80.1, math.nan])
def test_temperature_out_of_range_is_nulled_alone(temperature):
    assert to_field((temperature, 0.45)) == {"t": None, "rh": 0.45}


@pytest.mark.parametrize("humidity", [-0.01, 1.01, 45.0, math.nan])
def test_humidity_out_of_range_is_nulled_alone(humidity):
    # 45.0 is a reading still in percent: out of range, not 4500 %.
    assert to_field((21.5, humidity)) == {"t": 21.5, "rh": None}


@pytest.mark.parametrize("reading", [(-40.0, 0.0), (80.0, 1.0)])
def test_range_bounds_are_kept(reading):
    assert to_field(reading) == {"t": reading[0], "rh": reading[1]}


@pytest.mark.parametrize(
    "reading", [(21.5, 0.45), (None, None), (21.5, 45.0), (99.0, 0.5), (None, 0.5)]
)
def test_every_field_passes_the_data_spec(reading):
    record = json.loads(json.dumps(DATA_EXAMPLE))
    record["m"]["dht22"] = to_field(reading)
    parse_record(json.dumps(record), forbid_extra=True)


# ---------------------------------------------------------------------
# DHT22.read()
# ---------------------------------------------------------------------


class FakeSensor:
    """dht.DHT22: answers with the next reading, or raises the next error."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.measured = 0
        self._now = None

    def measure(self):
        self.measured += 1
        answer = self.answers.pop(0)
        if isinstance(answer, OSError):
            raise answer
        self._now = answer

    def temperature(self):
        return self._now[0]

    def humidity(self):
        return self._now[1]


def sensor_with(*answers) -> DHT22:
    sensor = DHT22()
    sensor._sensor = FakeSensor(*answers)
    return sensor


def test_read_gives_humidity_as_fraction():
    sensor = sensor_with((21.5, 45.0))
    assert sensor.read() == (21.5, 0.45)
    assert sensor.present
    assert sensor.problem is None


def test_failed_read_is_none_and_a_problem():
    sensor = sensor_with(OSError(110))
    assert sensor.read() == (None, None)
    assert not sensor.present
    assert sensor.problem == "DHT22 read failed"
    assert sensor.errno == 110


def test_error_without_errno_still_has_an_int_code():
    sensor = sensor_with(OSError("checksum"))
    sensor.read()
    assert sensor.errno == 0


def test_not_present_before_the_first_read():
    assert not sensor_with().present


def test_read_within_the_interval_reuses_the_last_reading(ticks):
    sensor = sensor_with((21.5, 45.0), (22.0, 50.0))
    sensor.read()
    ticks.advance(1999)
    assert sensor.read() == (21.5, 0.45)
    assert sensor._sensor.measured == 1


def test_read_after_the_interval_asks_the_sensor_again(ticks):
    sensor = sensor_with((21.5, 45.0), (22.0, 50.0))
    sensor.read()
    ticks.advance(2000)
    assert sensor.read() == (22.0, 0.5)
    assert sensor._sensor.measured == 2


def test_recovery_clears_the_problem(ticks):
    sensor = sensor_with(OSError(5), (21.5, 45.0))
    sensor.read()
    ticks.advance(2000)
    sensor.read()
    assert sensor.present
    assert sensor.problem is None
    assert sensor.errno == 0
