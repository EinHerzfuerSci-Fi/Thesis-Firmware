"""
The LED driver's timing arithmetic and the capture bookkeeping of Leds.

The state machines are stubs, so nothing here proves the PIO program; it
pins down the FIFO words the program is written against and the waits the
capture cycle relies on.
"""

import pytest
from drivers.leds import (
    PROG,
    Leds,
    dark_word,
    period_cycles,
    phase_word,
    pwm_word,
)

PIO_HZ = 10_000_000
PWM_HZ = 10_000

LEVEL_BIT = 1 << 15


def split(word: int) -> tuple:
    """A period word as (high cycles, level bit, low cycles) on the pin."""
    return (word & 0x7FFF) + 2, (word >> 15) & 1, (word >> 16) + 6


class TestPeriodCycles:
    def test_default_clock_gives_1000_steps(self):
        assert period_cycles(PIO_HZ, PWM_HZ) == 1000

    def test_pwm_must_divide_the_clock(self):
        with pytest.raises(ValueError, match="divide"):
            period_cycles(PIO_HZ, 7_000)

    def test_pwm_must_be_a_multiple_of_1000(self):
        with pytest.raises(ValueError, match="multiple of 1000"):
            period_cycles(PIO_HZ, 2_500)

    def test_period_must_fit_the_program(self):
        with pytest.raises(ValueError, match="out of range"):
            period_cycles(PIO_HZ, 2_000_000)  # 5 cycles, less than the overhead
        with pytest.raises(ValueError, match="out of range"):
            period_cycles(125_000_000, 1_000)  # 125000 cycles, over 15 bit
        assert period_cycles(32_000_000, 1_000) == 32_000  # fits 15 bit


class TestPwmWord:
    def test_full_duty_holds_the_pin_high_and_reports_1(self):
        word, actual = pwm_word(1.0, 1000)
        assert word == (994 - 2) | LEVEL_BIT | ((6 - 6) << 16)
        assert split(word) == (994, 1, 6)
        assert actual == 1.0

    def test_just_below_full_clamps_to_the_minimum_low_gap(self):
        word, actual = pwm_word(0.999, 1000)
        assert split(word) == (994, 0, 6)
        assert actual == 0.994

    def test_half_duty_splits_the_period(self):
        word, actual = pwm_word(0.5, 1000)
        assert word == (500 - 2) | ((500 - 6) << 16)
        assert actual == 0.5

    def test_tiny_duty_clamps_to_the_minimum_high(self):
        word, actual = pwm_word(0.001, 1000)
        assert split(word) == (2, 0, 998)
        assert actual == 0.002

    def test_high_and_low_always_sum_to_the_period(self):
        for duty in (0.01, 0.25, 0.333, 0.9, 0.999, 1.0):
            high, _, low = split(pwm_word(duty, 1000)[0])
            assert high + low == 1000

    def test_level_bit_only_for_full_duty(self):
        for duty in (0.01, 0.5, 0.999):
            assert split(pwm_word(duty, 1000)[0])[1] == 0

    def test_longest_period_fits_the_high_field(self):
        period = period_cycles(32_000_000, 1_000)
        high, level, low = split(pwm_word(1.0, period)[0])
        assert (high, level, low) == (period - 6, 1, 6)


class TestPhaseWord:
    def test_counts_periods(self):
        assert phase_word(20, PWM_HZ) == 200
        assert phase_word(1, 1_000) == 1

    def test_no_phase_is_zero_periods(self):
        assert phase_word(0, PWM_HZ) == 0

    def test_rejects_a_negative_phase(self):
        with pytest.raises(ValueError, match="shorter than nothing"):
            phase_word(-1, PWM_HZ)


class TestDarkWord:
    def test_counts_cycles_minus_one(self):
        assert dark_word(20, PIO_HZ) == 200_000 - 1
        assert dark_word(1, PIO_HZ) == 10_000 - 1

    def test_no_phase_is_the_shortest_countdown(self):
        assert dark_word(0, PIO_HZ) == 0

    def test_rejects_a_negative_phase(self):
        with pytest.raises(ValueError, match="shorter than nothing"):
            dark_word(-1, PIO_HZ)

    def test_rejects_more_than_the_counter_holds(self):
        with pytest.raises(ValueError, match="32 bit"):
            dark_word(500_000, PIO_HZ)


@pytest.fixture
def leds():
    return Leds(pio_hz=PIO_HZ, pwm_hz=PWM_HZ)


class TestLeds:
    def test_illuminate_reports_what_the_hardware_runs(self, leds):
        setpoints = leds.illuminate({"nir": 1.0}, 20, 20, 0, 200)
        assert setpoints == {"nir": 1.0, "blue": 0.0, "vis": 0.0}

    def test_illuminate_reports_a_dimmed_duty(self, leds):
        setpoints = leds.illuminate({"vis": 0.2}, 20, 20, 0, 200)
        assert setpoints == {"nir": 0.0, "blue": 0.0, "vis": 0.2}

    def test_illuminate_queues_the_five_words_in_phase_order(self, leds):
        pulses = []
        leds._channels["nir"].pulse = lambda *words: pulses.append(words)
        leds.illuminate({"nir": 0.5}, 100, 20, 5, 200)
        period, _ = pwm_word(0.5, 1000)
        assert pulses == [
            (
                period,
                dark_word(100, PIO_HZ),
                phase_word(20, PWM_HZ),
                dark_word(5, PIO_HZ),
                phase_word(200, PWM_HZ),
            )
        ]

    def test_dark_settles_by_waiting_out_its_gap(self, leds, ticks):
        assert leds.illuminate({}, 20, 0, 0, 0) == {"nir": 0.0, "blue": 0.0, "vis": 0.0}
        assert leds.wait_settled(50) is True
        assert ticks.now == 20
        leds.wait_done()
        assert ticks.now == 20

    def test_lit_channel_waits_for_its_irq(self, leds, ticks):
        leds.illuminate({"blue": 0.5}, 20, 20, 0, 200)
        assert leds.wait_settled(50) is False
        assert ticks.now > 90  # gap and settle time plus the timeout
        leds._channels["blue"].settled = True
        assert leds.wait_settled(50) is True

    def test_wait_done_runs_to_the_end_of_the_hold(self, leds, ticks):
        leds.illuminate({"vis": 0.2}, 20, 20, 0, 200)
        leds.wait_done()
        assert ticks.now == 240
        leds.wait_done()  # idempotent
        assert ticks.now == 240

    def test_gated_capture_is_done_at_its_irq(self, leds, ticks):
        leds.illuminate({"blue": 1.0}, 100, 200, 5, 0)
        leds._channels["blue"].settled = True
        assert leds.wait_settled(50) is True
        leds.wait_done()
        assert ticks.now == 305

    def test_off_forgets_the_running_capture(self, leds, ticks):
        leds.illuminate({"nir": 1.0}, 20, 20, 0, 200)
        leds.off()
        leds.wait_done()
        assert ticks.now == 0

    def test_sustain_queues_a_pulse_without_holding_wait_done(self, leds, ticks):
        pulses = []
        leds._channels["blue"].pulse = lambda *words: pulses.append(words)
        leds.illuminate({"blue": 1.0}, 20, 20, 0, 200)
        leds.sustain({"nir": 0.0, "blue": 1.0, "vis": 0.0}, 5000)
        period, _ = pwm_word(1.0, 1000)
        assert pulses[-1] == (period, 0, 0, 0, phase_word(5000, PWM_HZ))
        leds.wait_done()
        assert ticks.now == 240  # the capture's pulse, not the steady one

    def test_next_illumination_cuts_the_steady_light(self, leds):
        cut = []
        for led_id, channel in leds._channels.items():
            channel.off = lambda led_id=led_id: cut.append(led_id)
        leds.illuminate({"nir": 1.0}, 20, 20, 0, 200)
        leds.sustain({"nir": 1.0}, 5000)
        assert cut == []
        leds.illuminate({}, 20, 0, 0, 0)
        assert cut == ["nir"]
        leds.illuminate({}, 20, 0, 0, 0)
        assert cut == ["nir"]  # cut once

    def test_off_forgets_the_steady_light(self, leds):
        leds.sustain({"blue": 1.0}, 5000)
        leds.off()
        assert leds._steady == []

    def test_info_names_every_led_and_the_program(self, leds):
        info = leds.info()
        assert [led["id"] for led in info["leds"]] == ["nir", "blue", "vis"]
        assert info["leds"][0] == {"id": "nir", "peak_nm": 860, "pin": 16}
        assert info["leds"][2]["peak_nm"] is None
        assert info["pio"] == {"hz": PIO_HZ, "prog": PROG}
        assert info["pwm"] == {"hz": PWM_HZ, "sync": False}
