"""
Run profiles the firmware ships with, keyed by name.

Each says which captures a cycle takes, with what sensor settings and LED
timing: per capture a gap with every LED off, the settle pulse before the
integration, a delay with the LED off again (a gated capture, which
integrates in the dark what lingers after its pulse) and the on time after
the integration starts. Frozen into the image like the rest of the code, so
the profiles a run can measure with are covered by the image's hash and a
run's cfg traces back to a firmware version. A new or changed profile is a
new firmware build.

PROFILES maps a name (^[a-z0-9_]+$, as cmd start names it) to the profile's
settings; DEFAULT is the one a start without a profile uses. The format of a
profile and the rules it has to pass are documented in run_profile.py.
"""

DEFAULT = "standard"

PROFILES = {
    # The reference the regulated profiles are compared against: every
    # capture at the calibrated 16x stage and a dark capture per integration,
    # so each dark subtracts without a gain or integration ratio. The NIR
    # capture, the weakest signal (the NIR LED is a 90 degree scatter source
    # behind a long aperture), integrates 1 s at the full 65535 count scale
    # with its own dark before it; blue and vis share the 150 ms dark that
    # precedes them. vis keeps 16x too and is dimmed to 1/8 instead, the same
    # exposure the 2x gain at full duty gave before. 100 ms gaps let light
    # linger out before each capture.
    "standard": {
        "sample_interval_s": 5,
        "pwm_hz": 10000,
        "gap_ms": 100,
        "settle_ms": 20,
        "on_ms": 170,
        "gain_control": {"mode": "fixed", "stages": None},
        "captures": [
            {
                "ill": "dark",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 3999,
            },
            {
                "ill": "nir",
                "led": {"nir": 1.0, "blue": 0.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 3999,
                "on_ms": 1020,
            },
            {
                "ill": "dark",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
            {
                "ill": "blue",
                "led": {"nir": 0.0, "blue": 1.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
            {
                "ill": "vis",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 0.125},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
        ],
    },
    # standard with every LED dimmed by PWM, the profile the PWM is checked
    # with on the hardware: period, high time and settle IRQ on each pin.
    "dimmed": {
        "sample_interval_s": 5,
        "pwm_hz": 10000,
        "gap_ms": 20,
        "settle_ms": 20,
        "on_ms": 200,
        "captures": [
            {
                "ill": "dark",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
            {
                "ill": "nir",
                "led": {"nir": 0.5, "blue": 0.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
            {
                "ill": "blue",
                "led": {"nir": 0.0, "blue": 0.5, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
            {
                "ill": "vis",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 0.2},
                "gain": 2,
                "atime": 29,
                "astep": 599,
            },
        ],
    },
    # standard regulated by the ams auto-gain (AN001051), for comparing gain
    # strategies; every capture starts on the lowest stage, 16x.
    "agc_ams": {
        "sample_interval_s": 5,
        "pwm_hz": 10000,
        "gap_ms": 20,
        "settle_ms": 20,
        "on_ms": 200,
        "gain_control": {"mode": "ams", "stages": [5, 7, 8]},
        "captures": [
            {
                "ill": "dark",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
            {
                "ill": "nir",
                "led": {"nir": 1.0, "blue": 0.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
            {
                "ill": "blue",
                "led": {"nir": 0.0, "blue": 1.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
            {
                "ill": "vis",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 1.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
        ],
    },
    # standard with each lit capture's gain predicted from the cycle's dark
    # capture; dark comes first, as the prediction needs it.
    "agc_dark": {
        "sample_interval_s": 5,
        "pwm_hz": 10000,
        "gap_ms": 20,
        "settle_ms": 20,
        "on_ms": 200,
        "gain_control": {"mode": "dark", "stages": [5, 7, 8]},
        "captures": [
            {
                "ill": "dark",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
            {
                "ill": "nir",
                "led": {"nir": 1.0, "blue": 0.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
            {
                "ill": "blue",
                "led": {"nir": 0.0, "blue": 1.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
            {
                "ill": "vis",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 1.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
        ],
    },
    # Stray light alone: every LED off, so the sensor sees only what reaches
    # it from outside, at standard's dark settings.
    "test_dark": {
        "sample_interval_s": 5,
        "pwm_hz": 10000,
        "gap_ms": 20,
        "settle_ms": 20,
        "on_ms": 200,
        "gain_control": {"mode": "fixed", "stages": None},
        "captures": [
            {
                "ill": "dark",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
        ],
    },
    # Delayed fluorescence under the blue LED: a prompt capture with the LED on
    # as in standard, then a gated one, where the LED is on for 200 ms and
    # the sensor integrates 5 ms after it went off, at the highest calibrated
    # gain below the 2048x stage. The gaps let what lingers from one capture
    # decay before the next; the dark capture's gap is its dark time after the
    # cycle before.
    "fluor_blue": {
        "sample_interval_s": 5,
        "pwm_hz": 10000,
        "gap_ms": 500,
        "settle_ms": 20,
        "on_ms": 200,
        "gain_control": {"mode": "fixed", "stages": None},
        "captures": [
            {
                "ill": "dark",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
            {
                "ill": "blue",
                "led": {"nir": 0.0, "blue": 1.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
            {
                "ill": "blue",
                "led": {"nir": 0.0, "blue": 1.0, "vis": 0.0},
                "gain": 11,
                "atime": 29,
                "astep": 599,
                "settle_ms": 200,
                "delay_ms": 5,
                "on_ms": 0,
            },
        ],
    },
    # fluor_blue's gated capture with the longest integration the sensor
    # takes, as test_nir_long does for the NIR: the same 200 ms blue pulse and
    # 5 ms delay, then 30 x 7700 steps are 642 ms per SMUX cycle, 1927 ms
    # exposure in the 18 channel mode, 3.85 times the counts of an
    # astep 1999 capture at the same gain, for the weak tail of the delayed
    # fluorescence. No prompt capture: at this gain and integration the blue
    # LED itself would clip every channel. The dark has the gated capture's
    # gain and integration, so it subtracts without a ratio; the step product
    # is above the 65535 count full scale, so a channel that sees real light
    # clips and sets sat. The cycle takes 5.06 s with both gaps, over the
    # 5 s of the other profiles, hence the 10 s interval; the gated capture
    # ends the cycle, so the LED is not steady.
    "fluor_long": {
        "sample_interval_s": 10,
        "pwm_hz": 10000,
        "gap_ms": 500,
        "settle_ms": 200,
        "on_ms": 200,
        "gain_control": {"mode": "fixed", "stages": None},
        "captures": [
            {
                "ill": "dark",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
                "gain": 11,
                "atime": 29,
                "astep": 7699,
            },
            {
                "ill": "blue",
                "led": {"nir": 0.0, "blue": 1.0, "vis": 0.0},
                "gain": 11,
                "atime": 29,
                "astep": 7699,
                "delay_ms": 5,
                "on_ms": 0,
            },
        ],
    },
    # What arrives under the blue LED, at standard's blue settings. The dark
    # capture every profile needs comes first, the stray light to subtract.
    # steady: the blue LED stays on between cycles, off only for the dark
    # capture, so the light can be seen and aligned during the test.
    "test_blue": {
        "sample_interval_s": 5,
        "pwm_hz": 10000,
        "gap_ms": 20,
        "settle_ms": 20,
        "on_ms": 200,
        "steady": True,
        "gain_control": {"mode": "fixed", "stages": None},
        "captures": [
            {
                "ill": "dark",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
            {
                "ill": "blue",
                "led": {"nir": 0.0, "blue": 1.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
        ],
    },
    # What arrives under the NIR LED, at standard's nir settings, with the
    # dark capture first and the LED steady between cycles as in test_blue.
    "test_nir": {
        "sample_interval_s": 5,
        "pwm_hz": 10000,
        "gap_ms": 20,
        "settle_ms": 20,
        "on_ms": 200,
        "steady": True,
        "gain_control": {"mode": "fixed", "stages": None},
        "captures": [
            {
                "ill": "dark",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
            {
                "ill": "nir",
                "led": {"nir": 1.0, "blue": 0.0, "vis": 0.0},
                "gain": 5,
                "atime": 29,
                "astep": 599,
            },
        ],
    },
    "test_nir_strong": {
        "sample_interval_s": 30,
        "pwm_hz": 10000,
        "gap_ms": 20,
        "settle_ms": 60,
        "on_ms": 1000,
        "steady": True,
        "gain_control": {"mode": "fixed", "stages": None},
        "captures": [
            {
                "ill": "dark",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
                "gain": 11,
                "atime": 29,
                "astep": 1999,
            },
            {
                "ill": "nir",
                "led": {"nir": 1.0, "blue": 0.0, "vis": 0.0},
                "gain": 11,
                "atime": 29,
                "astep": 1999,
            },
        ],
    },
    # test_nir_strong with the longest integration the 2000 ms NIR pulse limit
    # allows: 30 x 7700 steps are 642 ms per SMUX cycle, 1927 ms exposure in
    # the 18 channel mode, 3.85 times test_nir_strong's counts. The step
    # product is above the 65535 count full scale, so a channel that sees
    # real light clips and sets sat; meant for a dark enclosure where only
    # the NIR LED reaches the sensor.
    "test_nir_long": {
        "sample_interval_s": 5,
        "pwm_hz": 10000,
        "gap_ms": 20,
        "settle_ms": 50,
        "on_ms": 1940,
        "steady": True,
        "gain_control": {"mode": "fixed", "stages": None},
        "captures": [
            {
                "ill": "dark",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
                "gain": 11,
                "atime": 29,
                "astep": 7699,
            },
            {
                "ill": "nir",
                "led": {"nir": 1.0, "blue": 0.0, "vis": 0.0},
                "gain": 11,
                "atime": 29,
                "astep": 7699,
            },
        ],
    },
    "test_strong": {
        "sample_interval_s": 30,
        "pwm_hz": 10000,
        "gap_ms": 20,
        "settle_ms": 100,
        "on_ms": 500,
        "steady": True,
        "gain_control": {"mode": "fixed", "stages": None},
        "captures": [
            {
                "ill": "dark",
                "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
                "gain": 11,
                "atime": 29,
                "astep": 999,
            },
            {
                "ill": "nir",
                "led": {"nir": 1.0, "blue": 0.0, "vis": 0.0},
                "gain": 11,
                "atime": 29,
                "astep": 999,
            },
            {
                "ill": "blue",
                "led": {"nir": 0.0, "blue": 1.0, "vis": 0.0},
                "gain": 11,
                "atime": 29,
                "astep": 999,
            },
        ],
    },
}
