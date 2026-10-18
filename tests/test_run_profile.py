"""The run profile: the shipped default loads, and every rule refuses."""

import json
from pathlib import Path

import pytest
from run_profile import Profile, ProfileError, exposure_ms, integration_ms

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROFILE = REPO_ROOT / "pico" / "profile.json"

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
        p = Profile.load(str(DEFAULT_PROFILE))
        assert p.name == "standard"
        assert p.sequence == ["dark", "nir", "blue", "vis"]
        assert p.pwm_hz == 10_000
        assert p.sample_interval_s == 5

    def test_info_fragment(self):
        p = Profile.load(str(DEFAULT_PROFILE))
        assert p.info() == {
            "capture": {
                "sequence": ["dark", "nir", "blue", "vis"],
                "settle_ms": 20,
                "on_ms": 200,
            }
        }

    def test_every_capture_covers_its_exposure(self):
        p = Profile.load(str(DEFAULT_PROFILE))
        for c in p.captures:
            assert c.on_ms >= c.exposure_ms + 10


class TestLoading:
    def test_missing_file(self, tmp_path):
        with pytest.raises(ProfileError, match="cannot read"):
            Profile.load(str(tmp_path / "none.json"))

    def test_broken_json(self, tmp_path):
        path = tmp_path / "profile.json"
        path.write_text("{")
        with pytest.raises(ProfileError, match="not valid JSON"):
            Profile.load(str(path))

    def test_defaults_come_from_the_config(self, tmp_path):
        path = tmp_path / "profile.json"
        path.write_text(json.dumps(profile()))
        p = Profile.load(str(path))
        assert (p.settle_ms, p.on_ms, p.pwm_hz, p.sample_interval_s) == (
            20,
            200,
            10_000,
            5,
        )
        assert p.captures[1].settle_ms == 20
        assert p.captures[1].on_ms == 200

    def test_capture_overrides_the_profile_timing(self):
        p = Profile.from_dict(
            profile(
                settle_ms=30,
                captures=[
                    capture("dark"),
                    capture("nir", settle_ms=50, on_ms=300),
                ],
            )
        )
        assert (p.captures[0].settle_ms, p.captures[0].on_ms) == (30, 200)
        assert (p.captures[1].settle_ms, p.captures[1].on_ms) == (50, 300)
        assert p.captures[1].pulse_ms == 350
        assert p.captures[1].lit == ["nir"]


class TestRules:
    @pytest.mark.parametrize(
        "data, message",
        [
            ({"captures": []}, "non-empty list"),
            (profile(name=""), "name"),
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
                profile(captures=[capture("dark"), capture("nir", on_ms=100)]),
                "shorter than the exposure",
            ),
            (
                profile(captures=[capture("dark"), capture("vis", on_ms=1000)]),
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
                    captures=[capture("dark")] + [capture("nir", on_ms=300)] * 4,
                ),
                "longer than the 1 s",
            ),
        ],
    )
    def test_refused(self, data, message):
        with pytest.raises(ProfileError, match=message):
            Profile.from_dict(data)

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
