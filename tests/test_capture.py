"""
The capture cycle: what it asks of the LEDs and the sensor, and that the
list it returns is a tcs3448 field the data spec accepts.
"""

import json
import time
from pathlib import Path

import pytest
from capture import Cycle
from datenspec.models import parse_record
from run_profile import Profile

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_EXAMPLE = json.loads(
    (REPO_ROOT / "Thesis-Datenspec" / "examples" / "valid" / "data.jsonl")
    .read_text()
    .splitlines()[0]
)

READING = {
    "lux": 12.5,
    "cct": 4500.0,
    "cie_x": 0.3127,
    "cie_y": 0.329,
    "sat": False,
    "raw": {
        "f1": 1,
        "f2": 2,
        "f3": 3,
        "f4": 4,
        "f5": 5,
        "f6": 6,
        "f7": 7,
        "f8": 8,
        "fz": 9,
        "fy": 10,
        "fxl": 11,
        "nir": 12,
        "vis": 13,
    },
}


class FakeLeds:
    """Records the illuminations and settles at once."""

    def __init__(self):
        self.calls = []
        self.sustained = []
        self.cut = False

    def illuminate(self, led, gap_ms, settle_ms, delay_ms, on_ms):
        self.calls.append((dict(led), gap_ms, settle_ms, delay_ms, on_ms))
        return {"nir": 0.0, "blue": 0.0, "vis": 0.0} | {
            k: v for k, v in led.items() if v > 0
        }

    def sustain(self, led, ms):
        self.sustained.append((dict(led), ms))

    def wait_settled(self, timeout_ms):
        return True

    def wait_done(self):
        pass

    def off(self):
        self.cut = True


class FakeSensor:
    """Answers after a fixed number of polls, with the reading given."""

    def __init__(
        self, present=True, polls=2, reading=READING, starts=True, resets=False
    ):
        self.present = present
        self.polls = polls
        self.reading = reading
        self.starts = starts
        self.started = []
        self.resets = 0
        self._reset_next = resets
        self._left = 0

    def start(self, gain, atime, astep):
        self.started.append((gain, atime, astep))
        self._left = self.polls
        if self._reset_next:
            self._reset_next = False
            self.resets += 1
            return False
        return self.starts

    def wait_ready(self, exposure_ms, timeout_ms):
        time.sleep_ms(int(exposure_ms))
        return True

    def measure(self):
        if self._left > 0:
            self._left -= 1
            return None
        return self.reading


@pytest.fixture
def profile():
    return Profile.load()


def test_runs_every_capture_in_order(profile):
    leds, sensor = FakeLeds(), FakeSensor()
    result = Cycle(leds, sensor, profile).run()

    assert [c["ill"] for c in result] == ["dark", "nir", "dark", "blue", "vis"]
    assert [c["led"] for c in result] == [
        {"nir": 0.0, "blue": 0.0, "vis": 0.0},
        {"nir": 1.0, "blue": 0.0, "vis": 0.0},
        {"nir": 0.0, "blue": 0.0, "vis": 0.0},
        {"nir": 0.0, "blue": 1.0, "vis": 0.0},
        {"nir": 0.0, "blue": 0.0, "vis": 0.125},
    ]
    assert sensor.started == [
        (5, 29, 3999),
        (5, 29, 3999),
        (5, 29, 599),
        (5, 29, 599),
        (5, 29, 599),
    ]
    assert leds.calls[0] == ({"nir": 0.0, "blue": 0.0, "vis": 0.0}, 100, 0, 0, 0)
    assert leds.calls[1] == ({"nir": 1.0, "blue": 0.0, "vis": 0.0}, 100, 20, 0, 1020)
    assert leds.calls[2] == ({"nir": 0.0, "blue": 0.0, "vis": 0.0}, 100, 0, 0, 0)
    assert leds.calls[4] == ({"nir": 0.0, "blue": 0.0, "vis": 0.125}, 100, 20, 0, 170)
    assert [c["gated"] for c in result] == [False] * 5
    assert not leds.cut


def test_gated_capture_is_flagged_and_queued_with_its_delay():
    leds = FakeLeds()
    result = Cycle(leds, FakeSensor(), Profile.load("fluor_blue")).run()
    assert [(c["ill"], c["gated"]) for c in result] == [
        ("dark", False),
        ("blue", False),
        ("blue", True),
    ]
    assert leds.calls[2] == ({"nir": 0.0, "blue": 1.0, "vis": 0.0}, 500, 200, 5, 0)
    assert result[2]["led"] == {"nir": 0.0, "blue": 1.0, "vis": 0.0}
    assert result[2]["gain"] == 11


def test_dt_grows_with_the_exposure(profile, ticks):
    result = Cycle(FakeLeds(), FakeSensor(), profile).run()
    dts = [c["dt"] for c in result]
    assert dts[0] == 0
    assert all(later - earlier >= 150 for earlier, later in zip(dts, dts[1:]))


@pytest.mark.parametrize("name", ["standard", "fluor_blue"])
def test_record_passes_the_data_spec(name):
    result = Cycle(FakeLeds(), FakeSensor(), Profile.load(name)).run()
    record = json.loads(json.dumps(DATA_EXAMPLE))
    record["m"]["tcs3448"] = result
    parse_record(json.dumps(record))


def test_absent_sensor_gives_none_without_touching_the_leds(profile):
    leds = FakeLeds()
    assert Cycle(leds, FakeSensor(present=False), profile).run() is None
    assert leds.calls == []


def test_sensor_that_does_not_start_aborts_and_cuts_the_leds(profile):
    leds = FakeLeds()
    assert Cycle(leds, FakeSensor(starts=False), profile).run() is None
    assert leds.cut


def test_sensor_that_never_answers_aborts(profile, ticks):
    leds = FakeLeds()
    assert Cycle(leds, FakeSensor(polls=10_000), profile).run() is None
    assert leds.cut


def test_abort_reports_through_on_error_after_the_leds_are_cut(profile):
    leds = FakeLeds()
    seen = []

    def on_error(reason):
        seen.append((reason, leds.cut))

    cycle = Cycle(leds, FakeSensor(starts=False), profile, on_error=on_error)
    assert cycle.run() is None
    assert len(seen) == 1
    reason, cut_first = seen[0]
    assert "sensor did not start" in reason
    assert cut_first


def test_reset_sensor_aborts_and_says_so(profile):
    leds = FakeLeds()
    seen = []
    cycle = Cycle(leds, FakeSensor(resets=True), profile, on_error=seen.append)
    assert cycle.run() is None
    assert len(seen) == 1
    assert "sensor had reset" in seen[0]
    assert leds.cut


def test_absent_sensor_is_not_an_abort(profile):
    seen = []
    cycle = Cycle(FakeLeds(), FakeSensor(present=False), profile, on_error=seen.append)
    assert cycle.run() is None
    assert seen == []


def test_plain_profile_sustains_nothing(profile):
    leds = FakeLeds()
    Cycle(leds, FakeSensor(), profile).run()
    assert leds.sustained == []


def test_steady_profile_keeps_the_last_led_on_for_an_interval():
    leds = FakeLeds()
    result = Cycle(leds, FakeSensor(), Profile.load("test_blue")).run()
    assert [c["ill"] for c in result] == ["dark", "blue"]
    assert leds.sustained == [({"nir": 0.0, "blue": 1.0, "vis": 0.0}, 5000)]


def test_aborted_steady_cycle_sustains_nothing():
    leds = FakeLeds()
    Cycle(leds, FakeSensor(starts=False), Profile.load("test_nir")).run()
    assert leds.sustained == []
    assert leds.cut
