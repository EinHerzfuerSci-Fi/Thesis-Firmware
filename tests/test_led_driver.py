"""
The LED driver's timing arithmetic and the capture bookkeeping of Leds.

The state machines are stubs, so nothing here proves the PIO program; it
pins down the FIFO words the program is written against and the waits the
capture cycle relies on.
"""

import pytest
from drivers.leds import PROG, Leds, period_cycles, phase_word, pwm_word

PIO_HZ = 10_000_000
PWM_HZ = 10_000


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
            period_cycles(125_000_000, 1_000)  # 125000 cycles, over 16 bit


class TestPwmWord:
    def test_full_duty_leaves_the_minimum_low_gap(self):
        word, actual = pwm_word(1.0, 1000)
        assert word == (995 - 3) | ((5 - 5) << 16)
        assert actual == 0.995

    def test_half_duty_splits_the_period(self):
        word, actual = pwm_word(0.5, 1000)
        assert word == (500 - 3) | ((500 - 5) << 16)
        assert actual == 0.5

    def test_tiny_duty_clamps_to_the_minimum_high(self):
        word, actual = pwm_word(0.001, 1000)
        assert word == 0 | ((997 - 5) << 16)
        assert actual == 0.003

    def test_high_and_low_always_sum_to_the_period(self):
        for duty in (0.01, 0.25, 0.333, 0.9, 0.999):
            word, _ = pwm_word(duty, 1000)
            high = (word & 0xFFFF) + 3
            low = (word >> 16) + 5
            assert high + low == 1000


class TestPhaseWord:
    def test_counts_periods_minus_one(self):
        assert phase_word(20, PWM_HZ) == 199
        assert phase_word(1, 1_000) == 0

    def test_rejects_less_than_one_period(self):
        with pytest.raises(ValueError, match="shorter than one"):
            phase_word(0, PWM_HZ)


@pytest.fixture
def leds():
    return Leds(pio_hz=PIO_HZ, pwm_hz=PWM_HZ)


class TestLeds:
    def test_illuminate_reports_what_the_hardware_runs(self, leds):
        setpoints = leds.illuminate({"nir": 1.0}, 20, 200)
        assert setpoints == {"nir": 0.995, "blue": 0.0, "vis": 0.0}

    def test_dark_settles_by_waiting_out_the_settle_time(self, leds, ticks):
        assert leds.illuminate({}, 20, 200) == {"nir": 0.0, "blue": 0.0, "vis": 0.0}
        assert leds.wait_settled(50) is True
        assert ticks.now == 20

    def test_lit_channel_waits_for_its_irq(self, leds, ticks):
        leds.illuminate({"blue": 0.5}, 20, 200)
        assert leds.wait_settled(50) is False
        assert ticks.now > 70  # settle time plus the timeout
        leds._channels["blue"].settled = True
        assert leds.wait_settled(50) is True

    def test_wait_done_runs_to_the_end_of_the_hold(self, leds, ticks):
        leds.illuminate({"vis": 0.2}, 20, 200)
        leds.wait_done()
        assert ticks.now == 220
        leds.wait_done()  # idempotent
        assert ticks.now == 220

    def test_off_forgets_the_running_capture(self, leds, ticks):
        leds.illuminate({"nir": 1.0}, 20, 200)
        leds.off()
        leds.wait_done()
        assert ticks.now == 0

    def test_info_names_every_led_and_the_program(self, leds):
        info = leds.info()
        assert [led["id"] for led in info["leds"]] == ["nir", "blue", "vis"]
        assert info["leds"][0] == {"id": "nir", "peak_nm": 860, "pin": 16}
        assert info["leds"][2]["peak_nm"] is None
        assert info["pio"] == {"hz": PIO_HZ, "prog": PROG}
        assert info["pwm"] == {"hz": PWM_HZ, "sync": False}
