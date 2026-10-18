# The conftest fixture for the fake tick counter is named ticks; the module
# under test is imported under another name so the two never shadow.
import clock as clock_mod
import pytest
from clock import MonotonicClock

DAY_MS = 24 * 60 * 60 * 1000


def test_starts_at_the_tick_count_not_at_zero(ticks):
    # ticks_ms starts at 0 on reset; time before the import is since boot too.
    ticks.now = 4_321
    assert MonotonicClock().now_ms() == 4_321


def test_follows_the_ticks_and_never_goes_back(ticks):
    c = MonotonicClock()
    seen = []
    for step in (0, 1, 999, 5_000, 0, 60_000):
        ticks.advance(step)
        seen.append(c.now_ms())
    assert seen == [0, 1, 1_000, 6_000, 6_000, 66_000]


def test_counts_on_across_the_tick_wrap(ticks):
    ticks.now = ticks.PERIOD - 500
    c = MonotonicClock()
    start = c.now_ms()
    ticks.advance(1_000)
    assert ticks.ticks_ms() == 500  # the raw counter wrapped
    assert c.now_ms() == start + 1_000


def test_counts_on_across_many_wraps(ticks):
    # 10 steps of 3.5 days, past three wraps of the 12.4 day period.
    ticks.now = ticks.PERIOD - 500
    c = MonotonicClock()
    start = c.now_ms()
    step = 300_000_000
    for _ in range(10):
        ticks.advance(step)
        c.now_ms()
    assert ticks.now > 3 * ticks.PERIOD
    assert c.now_ms() == start + 10 * step


def test_a_gap_just_under_half_the_period_is_still_counted(ticks):
    c = MonotonicClock()
    ticks.advance(ticks.HALF - 1)
    assert c.now_ms() == ticks.HALF - 1


def test_a_gap_of_half_the_period_or_more_is_the_documented_limit(ticks):
    # About 6.2 days without a call: ticks_diff cannot tell the direction
    # any more. The main loop and the watchdog keep this from happening.
    c = MonotonicClock()
    ticks.advance(ticks.HALF)
    assert c.now_ms() < 0


@pytest.mark.parametrize("days", [1, 12.4, 30, 365])
def test_long_uptimes_stay_exact_in_ms(ticks, days):
    c = MonotonicClock()
    target = int(days * DAY_MS) + 123
    while ticks.now < target:
        ticks.advance(min(DAY_MS, target - ticks.now))
        c.now_ms()
    assert c.now_ms() == target
    assert isinstance(c.now_ms(), int)


def test_module_now_ms_is_one_shared_clock(ticks):
    first = clock_mod.now_ms()
    ticks.advance(250)
    assert clock_mod.now_ms() - first == 250
