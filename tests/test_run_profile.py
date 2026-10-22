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


def profile(**overrides):
    data = {"captures": [capture("dark"), capture("nir")]}
    data.update(overrides)
    return data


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
        assert p.sequence == ["dark", "nir", "blue", "vis"]
        assert p.pwm_hz == 10_000
        assert p.sample_interval_s == 5

    def test_cfg(self):
        p = Profile.load()
        assert p.cfg() == {
            "sample_interval_ms": 5000,
            "capture": {
                "sequence": ["dark", "nir", "blue", "vis"],
                "settle_ms": 20,
                "on_ms": 200,
                "gain_control": {"mode": "fixed", "stages": None},
            },
        }

    def test_every_capture_covers_its_exposure(self):
        p = Profile.load()
        for c in p.captures:
            assert c.on_ms >= c.exposure_ms + 10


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


class TestLoading:
    def test_defaults_come_from_the_config(self):
        p = Profile.from_dict(profile())
        assert (p.settle_ms, p.on_ms, p.pwm_hz, p.sample_interval_s) == (
            20,
            200,
            10_000,
            5,
        )
        assert p.captures[1].settle_ms == 20
        assert p.captures[1].on_ms == 200

    def test_profile_timing_applies_to_every_capture(self):
        p = Profile.from_dict(profile(settle_ms=30, on_ms=300))
        for c in p.captures:
            assert (c.settle_ms, c.on_ms, c.pulse_ms) == (30, 300, 330)
        assert p.captures[0].lit == []
        assert p.captures[1].lit == ["nir"]

    @pytest.mark.parametrize("key", ["settle_ms", "on_ms"])
    def test_capture_timing_is_refused(self, key):
        data = profile(captures=[capture("dark"), capture("nir", **{key: 300})])
        with pytest.raises(ProfileError, match="once for the whole profile"):
            Profile.from_dict(data)


class TestRules:
    @pytest.mark.parametrize(
        "data, message",
        [
            ({"captures": []}, "non-empty list"),
            (profile(pwm_hz=2500), "multiple of 1000"),
            (profile(pwm_hz=True), "pwm_hz must be an integer"),
            (profile(sample_interval_s=0), "at least 1"),
            (profile(captures=[capture("nir")]), "exactly one dark"),
            (profile(captures=[capture("dark"), capture("dark")]), "exactly one dark"),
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
                profile(on_ms=100),
                "shorter than the exposure",
            ),
            (
                profile(on_ms=1000, captures=[capture("dark"), capture("vis")]),
                "vis on for 1020 ms",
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
