"""
Gain control: the fixed reference, the ams auto-gain and the dark prediction,
each fed a sequence of readings, and the gains they pick for the next capture.

Full scale at the profiles' 29/599 is 18000 counts, so the ams window is
9000 to 16200 counts and the prediction target 14400.
"""

import json

import pytest
from capture import Cycle
from datenspec.models import parse_record
from gain import AmsGain, DarkGain, FixedGain, for_profile, full_scale, gain_factor
from run_profile import Profile
from test_capture import DATA_EXAMPLE, FakeLeds

STAGES = [5, 7, 8]  # 16x, 64x, 128x
FS = 18000


@pytest.fixture
def captures():
    return {c.ill: c for c in Profile.load("agc_ams").captures}


def reading(gain: int, counts: float, sat: bool = False) -> dict:
    """A capture whose highest channel holds counts, the others less."""
    counts = int(counts)
    return {
        "gain": gain,
        "atime": 29,
        "astep": 599,
        "sat": sat,
        "raw": {
            "f1": counts,
            "f2": counts // 2,
            "nir": counts // 4,
            "vis": counts // 3,
            "vis_2": None,
            "vis_3": None,
        },
    }


def test_arithmetic():
    assert full_scale(29, 599) == FS
    assert full_scale(255, 65534) == 65535
    assert [gain_factor(g) for g in STAGES] == [16.0, 64.0, 128.0]


def test_fixed_keeps_the_profile_gain(captures):
    fixed = FixedGain()
    fixed.observe(captures["nir"], reading(5, FS, sat=True), None)
    assert fixed.gain(captures["nir"], None) == 5


# ---------------------------------------------------------------------
# ams AN001051
# ---------------------------------------------------------------------


class TestAms:
    def feed(self, ams, capture, *readings):
        for r in readings:
            ams.observe(capture, r, None)
        return ams.gain(capture, None)

    def test_starts_on_the_capture_gain(self, captures):
        assert AmsGain(STAGES).gain(captures["nir"], None) == 5

    def test_noise_moves_halfway_up(self, captures):
        ams = AmsGain(STAGES)
        assert self.feed(ams, captures["nir"], reading(5, 2000)) == 7
        assert self.feed(ams, captures["nir"], reading(7, 4000)) == 8

    def test_saturation_halves_the_stage(self, captures):
        ams = AmsGain(STAGES)
        ams.set_position(captures["nir"], 2)
        assert self.feed(ams, captures["nir"], reading(8, FS, sat=True)) == 7
        assert self.feed(ams, captures["nir"], reading(7, FS, sat=True)) == 5
        assert self.feed(ams, captures["nir"], reading(5, FS, sat=True)) == 5

    def test_inside_the_window_the_gain_stays(self, captures):
        ams = AmsGain(STAGES)
        ams.set_position(captures["nir"], 1)
        assert self.feed(ams, captures["nir"], reading(7, 0.6 * FS)) == 7
        assert self.feed(ams, captures["nir"], reading(7, 0.89 * FS)) == 7

    def test_above_the_window_scales_down(self, captures):
        ams = AmsGain(STAGES)
        ams.set_position(captures["nir"], 2)
        # 0.95 FS at 128x is 0.475 FS at 64x.
        assert self.feed(ams, captures["nir"], reading(8, 0.95 * FS)) == 7

    def test_search_does_not_return_to_a_saturating_stage(self, captures):
        ams = AmsGain(STAGES)
        ams.set_position(captures["nir"], 2)
        # Saturated at 128x, then dim at 64x: noise would move up, but not
        # back onto 128x until a reading inside the window clears the memory.
        assert self.feed(ams, captures["nir"], reading(8, FS, sat=True)) == 7
        assert self.feed(ams, captures["nir"], reading(7, 3000)) == 7
        assert self.feed(ams, captures["nir"], reading(7, 0.6 * FS)) == 7
        assert self.feed(ams, captures["nir"], reading(7, 3000)) == 8

    def test_illuminations_are_regulated_apart(self, captures):
        ams = AmsGain(STAGES)
        ams.observe(captures["nir"], reading(5, 2000), None)
        assert ams.gain(captures["nir"], None) == 7
        assert ams.gain(captures["vis"], None) == 5

    def test_failed_reading_changes_nothing(self, captures):
        ams = AmsGain(STAGES)
        assert self.feed(ams, captures["nir"], None) == 5


# ---------------------------------------------------------------------
# Prediction from the dark capture
# ---------------------------------------------------------------------


class TestDark:
    def cycle(self, control, captures, ambient_16x, lit_counts=None):
        """One cycle of dark and nir; returns the gain nir was given."""
        dark_capture, nir = captures["dark"], captures["nir"]
        dark_gain = control.gain(dark_capture, None)
        counts = ambient_16x * gain_factor(dark_gain) / 16
        dark = reading(dark_gain, min(FS, counts), sat=counts >= FS)
        control.observe(dark_capture, dark, dark)
        gain = control.gain(nir, dark)
        if lit_counts is not None:
            counts = lit_counts(gain)
            control.observe(nir, reading(gain, counts, sat=counts >= FS), dark)
        return gain

    def led(self, ambient_16x, share_16x):
        # What nir reads at a gain: ambient plus LED, both scaled from 16x.
        def counts(gain):
            return min(FS, (ambient_16x + share_16x) * gain_factor(gain) / 16)

        return counts

    def test_first_cycle_runs_on_the_ams_rule(self, captures):
        control = DarkGain(STAGES)
        assert self.cycle(control, captures, 900) == 5

    def test_learned_share_picks_the_highest_safe_stage(self, captures):
        control = DarkGain(STAGES)
        light = self.led(900, 1800)
        self.cycle(control, captures, 900, light)
        # 2700 counts at 16x predict 10800 at 64x and 21600 at 128x; the
        # target is 14400, so 64x.
        assert self.cycle(control, captures, 900, light) == 7

    def test_brighter_ambient_lowers_the_gain_in_the_same_cycle(self, captures):
        control = DarkGain(STAGES)
        self.cycle(control, captures, 900, self.led(900, 1800))
        assert self.cycle(control, captures, 900, self.led(900, 1800)) == 7
        # Ambient doubles: 1800 dark at 16x reads 14400 at the dark's 128x,
        # and nir is predicted at 14400 on 64x, right at the target.
        assert self.cycle(control, captures, 1800, self.led(1800, 1800)) == 7
        # A bit more: 2000 + 1800 predict 15200 on 64x, over the target.
        assert self.cycle(control, captures, 2000) == 5

    def test_saturated_dark_puts_the_lit_capture_on_the_lowest_stage(self, captures):
        control = DarkGain(STAGES)
        ams = AmsGain(STAGES)
        light = self.led(900, 1800)
        for _ in range(2):
            self.cycle(control, captures, 900, light)
            ams.observe(
                captures["nir"],
                reading(
                    ams.gain(captures["nir"], None),
                    light(ams.gain(captures["nir"], None)),
                ),
                None,
            )
        # A cloud gap: ambient threefold. ams keeps nir on 64x, where it
        # saturates (4500 at 16x, 18000 at 64x); the dark capture, regulated
        # up to 128x in the dim light, saturates first and warns in time.
        assert ams.gain(captures["nir"], None) == 7
        assert self.led(2700, 1800)(7) >= FS
        assert self.cycle(control, captures, 2700) == 5

    def test_saturated_lit_capture_drops_the_share(self, captures):
        control = DarkGain(STAGES)
        self.cycle(control, captures, 900, self.led(900, 1800))
        self.cycle(control, captures, 900, lambda gain: FS)  # saturates at 64x
        # No share: back to the ams rule, which halved the stage.
        assert self.cycle(control, captures, 900) == 5

    def test_dark_capture_itself_is_regulated_like_ams(self, captures):
        control = DarkGain(STAGES)
        dark = reading(5, 2000)
        control.observe(captures["dark"], dark, dark)
        assert control.gain(captures["dark"], None) == 7


# ---------------------------------------------------------------------
# In the capture cycle
# ---------------------------------------------------------------------


class ScriptedSensor:
    """Gives each capture a reading at the gain it was started with."""

    present = True
    resets = 0

    def __init__(self, counts_at):
        self.counts_at = counts_at
        self.started = []

    def start(self, gain, atime, astep):
        self.started.append(gain)
        return True

    def wait_ready(self, exposure_ms, timeout_ms):
        return True

    def measure(self):
        gain = self.started[-1]
        counts = int(self.counts_at(len(self.started) - 1, gain))
        return {
            "raw": {
                "f1": counts,
                "f2": 0,
                "f3": 0,
                "f4": 0,
                "f5": 0,
                "f6": 0,
                "f7": 0,
                "f8": 0,
                "fz": 0,
                "fy": 0,
                "fxl": 0,
                "nir": 0,
                "vis": 0,
            },
            "sat": counts >= FS,
            "lux": None,
            "cct": None,
            "cie_x": None,
            "cie_y": None,
        }


@pytest.mark.parametrize("name", ["standard", "agc_ams", "agc_dark"])
def test_every_strategy_records_the_gain_it_used(name):
    profile = Profile.load(name)
    sensor = ScriptedSensor(lambda i, gain: min(FS, 200 * gain_factor(gain)))
    cycle = Cycle(FakeLeds(), sensor, profile)
    assert cycle.gains.mode == for_profile(profile).mode
    n = len(profile.captures)
    for _ in range(3):
        result = cycle.run()
        assert [c["gain"] for c in result] == sensor.started[-n:]
        record = json.loads(json.dumps(DATA_EXAMPLE))
        record["m"]["tcs3448"] = result
        parse_record(json.dumps(record))


def test_regulated_cycle_climbs_in_dim_light():
    # 200 counts per unit of gain: 3200 at 16x is noise, 12800 at 64x is in
    # the window. The second cycle runs every capture on 64x.
    profile = Profile.load("agc_ams")
    sensor = ScriptedSensor(lambda i, gain: 200 * gain_factor(gain))
    cycle = Cycle(FakeLeds(), sensor, profile)
    cycle.run()
    cycle.run()
    assert sensor.started[:4] == [5, 5, 5, 5]
    assert sensor.started[4:] == [7, 7, 7, 7]


def test_cfg_reports_the_strategy():
    cfg = Profile.load("agc_dark").cfg()
    assert cfg["capture"]["gain_control"] == {"mode": "dark", "stages": [5, 7, 8]}
