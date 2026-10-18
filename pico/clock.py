"""
Monotonic milliseconds since boot, the time base of the header field up.

ticks_ms wraps after 2**30 ms (about 12.4 days on the rp2 port), and
ticks_diff only compares correctly within half of that. MonotonicClock adds
up the differences in a Python int, which never overflows, so up keeps
counting across the wrap. The one condition: now_ms is called at least once
per half period (about 6.2 days). The main loop calls it every cycle, and the
watchdog resets a loop that stops.

Time stays an int in milliseconds here, exact on any build. Converting to
seconds belongs where the record is built; see records.py for what single
and double floats do to it.

Short intervals that never span a wrap (MQTT backoff and ping, the storage
flush timer) may keep using ticks_diff directly.
"""

import time

# MicroPython-only; CPython's typeshed, which mypy reads for time, lacks them.
_ticks_ms = time.ticks_ms  # type: ignore[attr-defined]
_ticks_diff = time.ticks_diff  # type: ignore[attr-defined]


class MonotonicClock:
    """Milliseconds since boot that never wrap."""

    def __init__(self) -> None:
        """
        Starts at the current tick count, not at zero.

        ticks_ms itself starts at zero on reset, so the time spent before
        this module was imported (mount, WLAN, NTP) is counted as well and
        the result means "since boot", not "since import".
        """
        self._last: int = _ticks_ms()
        self._total_ms: int = self._last

    def now_ms(self) -> int:
        """
        Returns the milliseconds since boot and advances the count.

        :return: Milliseconds since boot, never smaller than the last result
        :rtype: int
        """
        now: int = _ticks_ms()
        self._total_ms += _ticks_diff(now, self._last)
        self._last = now
        return self._total_ms


# The one clock of the firmware; records, sampler and NTP all read it.
_clock = MonotonicClock()


def now_ms() -> int:
    """
    Returns the milliseconds since boot from the firmware's clock.

    :return: Milliseconds since boot, monotonic and without wrap
    :rtype: int
    """
    return _clock.now_ms()
