"""
m.ds18b20: how one bus read becomes the field the data spec accepts.
"""

import json
from pathlib import Path

import pytest
from datenspec.models import parse_record
from drivers.ds18b20 import to_field

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_EXAMPLE = json.loads(
    (REPO_ROOT / "Thesis-Datenspec" / "examples" / "valid" / "data.jsonl")
    .read_text()
    .splitlines()[0]
)

ROM = "28ff641e8016043c"
OTHER_ROM = "28aa000000000001"


def test_one_sensor_is_a_map_with_its_rom():
    assert to_field({ROM: 21.5}) == ({ROM: 21.5}, None)


def test_failed_conversion_keeps_the_key():
    assert to_field({ROM: None}) == ({ROM: None}, None)


def test_empty_bus_is_null_not_an_empty_map():
    assert to_field({}) == (None, None)


def test_more_than_one_sensor_is_null_and_a_problem():
    field, problem = to_field({ROM: 21.5, OTHER_ROM: 22.0})
    assert field is None
    assert "2 DS18B20" in problem


@pytest.mark.parametrize("temperature", [-55.1, 125.1, 130.0])
def test_out_of_range_reading_is_null(temperature):
    assert to_field({ROM: temperature}) == ({ROM: None}, None)


@pytest.mark.parametrize("temperature", [-55.0, 125.0])
def test_range_bounds_are_kept(temperature):
    assert to_field({ROM: temperature}) == ({ROM: temperature}, None)


@pytest.mark.parametrize(
    "readings", [{ROM: 21.5}, {ROM: None}, {}, {ROM: 1.0, OTHER_ROM: 2.0}, {ROM: 200.0}]
)
def test_every_field_passes_the_data_spec(readings):
    record = json.loads(json.dumps(DATA_EXAMPLE))
    record["m"]["ds18b20"], _ = to_field(readings)
    parse_record(json.dumps(record), forbid_extra=True)
