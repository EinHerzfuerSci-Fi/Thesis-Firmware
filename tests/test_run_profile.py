"""The run profile: the profiles in the image load, and every rule refuses."""

import json
from pathlib import Path

import profiles
import pytest
from datenspec.models import FORBID_EXTRA, parse_record
from datenspec.models.profile import RunConfig
from records import RecordBuilder
from run_profile import (
    Profile,
    ProfileError,
    exposure_ms,
    integration_ms,
    profiles_info,
)

EXAMPLES = (
    Path(__file__).resolve().parent.parent / "Thesis-Datenspec" / "examples" / "valid"
)

SENSOR = {"gain": 5, "atime": 29, "astep": 599}
OFF = {"nir": 0.0, "blue": 0.0, "vis": 0.0}


def capture(ill, **overrides):
    led = dict(OFF)
    if ill != "dark":
        led[ill] = 1.0
    raw = {"ill": ill, "led": led, **SENSOR}
    raw.update(overrides)
    return raw


def gated(ill="blue", **overrides):
    timing = {"settle_ms": 200, "delay_ms": 5, "on_ms": 0}
    timing.update(overrides)
    return capture(ill, **timing)


def profile(**overrides):
    data = {"captures": [capture("dark"), capture("nir")]}
    data.update(overrides)
    return data


def step(ill, gap_ms, settle_ms, delay_ms, on_ms):
    return {
        "ill": ill,
        "gap_ms": gap_ms,
        "settle_ms": settle_ms,
        "delay_ms": delay_ms,
        "on_ms": on_ms,
    }


class TestExposure:
    def test_integration_from_the_registers(self):
        assert integration_ms(29, 599) == pytest.approx(50.04)

    def test_exposure_is_three_cycles_in_18_channel_mode(self):
        assert exposure_ms(29, 599) == pytest.approx(150.12)
        assert exposure_ms(29, 599, smux_mode=0) == pytest.approx(50.04)


class TestDefaultProfile:
    def test_loads(self):
        p = Profile.load()
        assert p.name == "standard"
        assert p.sequence == ["dark", "nir", "dark", "blue", "vis"]
        assert p.pwm_hz == 10_000
        assert p.sample_interval_s == 5

    def test_cfg(self):
        p = Profile.load()
        assert p.cfg() == {
            "sample_interval_ms": 5000,
            "capture": {
                "captures": [
                    step("dark", 100, 0, 0, 0),
                    step("nir", 100, 20, 0, 1020),
                    step("dark", 100, 0, 0, 0),
                    step("blue", 100, 20, 0, 170),
                    step("vis", 100, 20, 0, 170),
                ],
                "gain_control": {"mode": "fixed", "stages": None},
            },
        }

    def test_every_lit_capture_covers_its_exposure(self):
        p = Profile.load()
        for c in p.captures:
            if c.lit:
                assert c.on_ms >= c.exposure_ms + 10

    def test_nothing_is_gated(self):
        assert not any(c.gated for c in Profile.load().captures)

    def test_one_gain_throughout_and_a_dark_per_integration(self):
        p = Profile.load()
        assert {c.gain for c in p.captures} == {5}
        dark_nir, nir, dark_vis, blue, vis = p.captures
        assert (dark_nir.atime, dark_nir.astep) == (nir.atime, nir.astep) == (29, 3999)
        for c in (dark_vis, blue, vis):
            assert (c.atime, c.astep) == (29, 599)
        assert vis.led["vis"] == 0.125


class TestImage:
    def test_default_is_in_the_image(self):
        assert profiles.DEFAULT in profiles.PROFILES

    @pytest.mark.parametrize("name", sorted(profiles.PROFILES))
    def test_every_profile_in_the_image_is_valid(self, name):
        assert Profile.load(name).name == name

    @pytest.mark.parametrize("name", sorted(profiles.PROFILES))
    def test_every_cfg_in_the_image_passes_the_spec(self, name):
        RunConfig.model_validate(Profile.load(name).cfg(), context={FORBID_EXTRA: True})

    def test_names(self):
        assert Profile.names() == sorted(profiles.PROFILES)

    def test_unknown_name(self):
        with pytest.raises(ProfileError, match="no profile 'none' in the image"):
            Profile.load("none")

    def test_fluor_blue_gates_its_second_blue_capture(self):
        p = Profile.load("fluor_blue")
        assert p.sequence == ["dark", "blue", "blue"]
        assert [c.gated for c in p.captures] == [False, False, True]
        assert p.cfg()["capture"]["captures"] == [
            step("dark", 500, 0, 0, 0),
            step("blue", 500, 20, 0, 200),
            step("blue", 500, 200, 5, 0),
        ]

    def test_fluor_long_gates_one_long_blue_capture_after_a_matching_dark(self):
        p = Profile.load("fluor_long")
        assert p.sequence == ["dark", "blue"]
        dark, blue = p.captures
        assert blue.gated
        assert (dark.gain, dark.atime, dark.astep) == (blue.gain, blue.atime, blue.astep)
        assert blue.exposure_ms == pytest.approx(1926.6, abs=1)
        assert p.cfg()["capture"]["captures"] == [
            step("dark", 500, 0, 0, 0),
            step("blue", 500, 200, 5, 0),
        ]


class TestLoading:
    def test_defaults_come_from_the_config(self):
        p = Profile.from_dict(profile())
        assert (p.pwm_hz, p.sample_interval_s) == (10_000, 5)
        nir = p.captures[1]
        assert (nir.gap_ms, nir.settle_ms, nir.delay_ms, nir.on_ms) == (20, 20, 0, 200)

    def test_profile_timing_applies_to_every_lit_capture(self):
        p = Profile.from_dict(profile(gap_ms=50, settle_ms=30, on_ms=300))
        dark, nir = p.captures
        assert (dark.gap_ms, dark.settle_ms, dark.delay_ms, dark.on_ms) == (50, 0, 0, 0)
        assert (nir.gap_ms, nir.settle_ms, nir.delay_ms, nir.on_ms) == (50, 30, 0, 300)
        assert nir.pulse_ms == 330
        assert dark.lit == []
        assert nir.lit == ["nir"]

    def test_capture_timing_overrides_the_profile(self):
        p = Profile.from_dict(
            profile(
                settle_ms=30,
                captures=[
                    capture("dark", gap_ms=1000),
                    capture("nir", settle_ms=5, on_ms=161),
                    capture("blue"),
                ],
            )
        )
        assert [c.gap_ms for c in p.captures] == [1000, 20, 20]
        assert [c.settle_ms for c in p.captures] == [0, 5, 30]
        assert [c.on_ms for c in p.captures] == [0, 161, 200]

    def test_a_dark_per_setting(self):
        p = Profile.from_dict(
            profile(
                captures=[
                    capture("dark", astep=3999),
                    capture("nir", astep=3999, on_ms=1020),
                    capture("dark"),
                    capture("blue"),
                ]
            )
        )
        assert p.sequence == ["dark", "nir", "dark", "blue"]
        assert [c.astep for c in p.captures] == [3999, 3999, 599, 599]
        RunConfig.model_validate(p.cfg(), context={FORBID_EXTRA: True})

    def test_gated_capture(self):
        p = Profile.from_dict(profile(captures=[capture("dark"), gated()]))
        c = p.captures[1]
        assert c.gated is True
        assert (c.settle_ms, c.delay_ms, c.on_ms) == (200, 5, 0)
        assert c.pulse_ms == 200
        # Gap, pulse, delay, then the exposure itself in the dark.
        assert c.duration_ms == 20 + 200 + 5 + 151

    def test_duration_of_a_lit_capture_is_its_phases(self):
        p = Profile.from_dict(profile())
        assert p.captures[0].duration_ms == 20 + 151
        assert p.captures[1].duration_ms == 20 + 20 + 200

    def test_cfg_reports_every_step(self):
        p = Profile.from_dict(
            profile(captures=[capture("dark", gap_ms=100), gated(gap_ms=0)])
        )
        assert p.cfg()["capture"]["captures"] == [
            step("dark", 100, 0, 0, 0),
            step("blue", 0, 200, 5, 0),
        ]
        RunConfig.model_validate(p.cfg(), context={FORBID_EXTRA: True})


class TestRules:
    @pytest.mark.parametrize(
        "data, message",
        [
            ({"captures": []}, "non-empty list"),
            (profile(pwm_hz=2500), "multiple of 1000"),
            (profile(pwm_hz=True), "pwm_hz must be an integer"),
            (profile(sample_interval_s=0), "at least 1"),
            (profile(gap_ms=-1), "gap_ms must be at least 0"),
            (profile(settle_ms="20"), "settle_ms must be an integer"),
            (profile(captures=[capture("nir")]), "at least one dark"),
            # Gated captures are lit, so they never stand in for a dark one.
            (profile(captures=[gated(), gated()]), "at least one dark"),
            (
                profile(
                    captures=[capture("dark", led={"nir": 0.1, "blue": 0, "vis": 0})]
                ),
                "every led at 0",
            ),
            (
                profile(captures=[capture("dark"), capture("nir", led=OFF)]),
                "needs led.nir above 0",
            ),
            (
                profile(captures=[capture("dark"), capture("nir", led={"nir": 1.0})]),
                "exactly the keys",
            ),
            (
                profile(
                    captures=[
                        capture("dark"),
                        capture("nir", led={"nir": 1.5, "blue": 0, "vis": 0}),
                    ]
                ),
                "within 0 and 1",
            ),
            (
                profile(captures=[capture("dark"), {**capture("nir"), "ill": "uv"}]),
                "ill must be one of",
            ),
            (
                profile(captures=[capture("dark"), capture("nir", gain=13)]),
                "gain must be within",
            ),
            (
                profile(captures=[capture("dark"), capture("nir", atime=256)]),
                "atime must be within",
            ),
            (
                profile(captures=[capture("dark"), capture("nir", astep=65535)]),
                "astep must be within",
            ),
            (
                profile(
                    captures=[
                        capture("dark"),
                        {"ill": "nir", "led": {"nir": 1, "blue": 0, "vis": 0}},
                    ]
                ),
                "gain is required",
            ),
            (
                profile(captures=[capture("dark"), capture("nir", gap_ms=-5)]),
                "capture 1: gap_ms must be at least 0",
            ),
            (
                profile(captures=[capture("dark"), capture("nir", delay_ms=1.5)]),
                "capture 1: delay_ms must be an integer",
            ),
            (
                profile(captures=[capture("dark", settle_ms=20), capture("nir")]),
                "dark capture has no LED phase",
            ),
            (
                profile(captures=[capture("dark", on_ms=200), capture("nir")]),
                "dark capture has no LED phase",
            ),
            (
                profile(captures=[capture("dark"), gated(settle_ms=0)]),
                "gated capture needs settle_ms above 0",
            ),
            (
                profile(captures=[capture("dark"), gated(on_ms=200)]),
                "gated capture has on_ms 0",
            ),
            (
                profile(captures=[capture("dark"), capture("nir", settle_ms=0)]),
                "lit capture needs settle_ms above 0",
            ),
            (
                profile(on_ms=100),
                "shorter than the exposure",
            ),
            (
                profile(captures=[capture("dark"), capture("nir", on_ms=0)]),
                "shorter than the exposure",
            ),
            (
                profile(on_ms=1000, captures=[capture("dark"), capture("vis")]),
                "vis on for 1020 ms",
            ),
            (
                profile(
                    captures=[capture("dark"), gated("vis", settle_ms=1001)],
                ),
                "vis on for 1001 ms",
            ),
            (
                profile(
                    sample_interval_s=1, captures=[capture("dark"), capture("vis")]
                ),
                "vis: mean duty",
            ),
            (
                profile(
                    sample_interval_s=1,
                    on_ms=300,
                    captures=[capture("dark")] + [capture("nir")] * 4,
                ),
                "longer than the 1 s",
            ),
            (
                # Gaps count towards the cycle too: 4 x 300 ms of dark.
                profile(
                    sample_interval_s=1,
                    gap_ms=300,
                    captures=[capture("dark")] + [capture("nir")] * 3,
                ),
                "longer than the 1 s",
            ),
        ],
    )
    def test_refused(self, data, message):
        with pytest.raises(ProfileError, match=message):
            Profile.from_dict(data)

    @pytest.mark.parametrize("name", ["", "Standard", "high-gain", None])
    def test_name_outside_the_spec_is_refused(self, name):
        with pytest.raises(ProfileError, match="name must match"):
            Profile.from_dict(profile(), name)

    def test_dimmed_vis_passes_the_mean_duty_limit(self):
        p = Profile.from_dict(
            profile(
                sample_interval_s=1,
                captures=[
                    capture("dark"),
                    capture("vis", led={"nir": 0, "blue": 0, "vis": 0.5}),
                ],
            )
        )
        assert p.captures[1].led == {"nir": 0.0, "blue": 0.0, "vis": 0.5}

    def test_gated_pulse_counts_towards_the_mean_duty(self):
        # 1 s interval, 150 ms pulse: 15 percent, under the vis limit of 20.
        Profile.from_dict(
            profile(
                sample_interval_s=1,
                captures=[capture("dark"), gated("vis", settle_ms=150)],
            )
        )
        with pytest.raises(ProfileError, match="vis: mean duty"):
            Profile.from_dict(
                profile(
                    sample_interval_s=1,
                    captures=[capture("dark"), gated("vis", settle_ms=250)],
                )
            )


class TestSteady:
    def test_off_by_default(self):
        assert Profile.from_dict(profile()).steady is False
        assert Profile.load().steady is False

    @pytest.mark.parametrize("name", ["test_blue", "test_nir"])
    def test_single_led_tests_are_steady(self, name):
        p = Profile.load(name)
        assert p.steady is True
        assert p.sequence == ["dark", name.removeprefix("test_")]

    def test_cfg_is_unchanged_by_it(self):
        plain = Profile.from_dict(profile())
        assert Profile.from_dict(profile(steady=True)).cfg() == plain.cfg()

    @pytest.mark.parametrize(
        "data, message",
        [
            (profile(steady=1), "steady must be true or false"),
            (
                profile(steady=True, captures=[capture("nir"), capture("dark")]),
                "lit last capture",
            ),
            (
                profile(steady=True, captures=[capture("dark"), gated()]),
                "ungated last capture",
            ),
            (
                profile(steady=True, captures=[capture("dark"), capture("vis")]),
                "vis is not rated for continuous duty",
            ),
        ],
    )
    def test_refused(self, data, message):
        with pytest.raises(ProfileError, match=message):
            Profile.from_dict(data)


class TestInfoProfiles:
    def test_group(self, monkeypatch):
        monkeypatch.setitem(profiles.PROFILES, "fast", profile())
        assert profiles_info() == {
            "names": [
                "agc_ams",
                "agc_dark",
                "dimmed",
                "fast",
                "fluor_blue",
                "fluor_long",
                "standard",
                "test_blue",
                "test_dark",
                "test_nir",
                "test_nir_long",
                "test_nir_strong",
                "test_strong",
            ],
            "default": "standard",
        }

    def test_info_record_with_it_passes_the_spec(self):
        """
        The firmware builds no full info record yet; its profiles group goes
        into the spec's example in place of the example's own.
        """
        line = (EXAMPLES / "info.jsonl").read_text().splitlines()[0]
        example = json.loads(line)
        body = {
            k: v
            for k, v in example.items()
            if k not in ("v", "k", "dev", "fw", "boot", "run", "seq", "up", "ts")
        }
        body["profiles"] = profiles_info()
        assert "sample_interval_ms" not in body["sys"]
        assert "capture" not in body
        builder = RecordBuilder(
            "e6614104032b5a2c", "1.0.0+f33c1c4", 3, now_ms=lambda: 0
        )
        parse_record(json.dumps(builder.build("info", body)), forbid_extra=True)
