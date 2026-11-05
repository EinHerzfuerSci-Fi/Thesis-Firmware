"""
One measurement cycle of the spectral sensor under the profile's illuminations.

For every capture of the profile: queue its phases on the LED gate (gap in
the dark, settle lit, delay dark), wait for the PIO's IRQ at the end of the
delay, start the sensor, wait for its data (the exposure slept out, or the
chip's INT edge where wired), read, and wait for the LEDs to switch off
before the next one. A gated capture's LEDs are already off
at the IRQ, so the sensor sees only what lingers after the pulse. A steady
profile keeps the last capture's LEDs on until the next cycle begins. The
result is the tcs3448 list of a data record. The gain of each capture comes
from the profile's gain control (see gain.py), which sees every capture of
the cycle in turn and, when it predicts, the most recent dark before each. Any failure
along the way cuts the LEDs and gives None, which the record carries as the
sensor not responding; a half cycle would pass as a measurement in the
analysis.
"""

import time

import gain
import watchdog
from datenspec_const import (
    F_ASTEP,
    F_ATIME,
    F_CCT,
    F_CIE_X,
    F_CIE_Y,
    F_DT,
    F_GAIN,
    F_GATED,
    F_ILL,
    F_LED,
    F_LUX,
    F_RAW,
    F_SAT,
    ILL_DARK,
)
from drivers.leds import Leds
from drivers.tcs3448 import TCS3448
from run_profile import Profile

# MicroPython-only; CPython's typeshed, which mypy reads for time, lacks them.
_ticks_ms = time.ticks_ms  # type: ignore[attr-defined]
_ticks_add = time.ticks_add  # type: ignore[attr-defined]
_ticks_diff = time.ticks_diff  # type: ignore[attr-defined]
_sleep_ms = time.sleep_ms  # type: ignore[attr-defined]

# Longest wait for the gate's IRQ beyond the end of the delay phase, and for
# the sensor's data-ready edge beyond its exposure and then again for a valid
# reading. All generous: on a working device none is hit.
SETTLE_TIMEOUT_MS = 50
READ_TIMEOUT_MS = 100


class Cycle:
    """
    Runs the profile's captures against one sensor and one set of LEDs.

    :ivar leds: The LED driver
    :type leds: Leds
    :ivar sensor: The spectral sensor
    :type sensor: TCS3448
    :ivar profile: The run profile
    :type profile: Profile
    :ivar gains: The run's gain control, carrying its state across cycles
    """

    def __init__(
        self, leds: Leds, sensor: TCS3448, profile: Profile, on_error=None
    ) -> None:
        """
        Binds the parts; nothing is touched until run().

        :param leds: The LED driver
        :param sensor: The spectral sensor
        :param profile: The run profile
        :param on_error: Called as on_error(reason) when a cycle aborts, so
            the failure becomes an err record; None prints it only
        :return: None
        """
        self.leds = leds
        self.sensor = sensor
        self.profile = profile
        self.gains = gain.for_profile(profile)
        self._on_error = on_error

    def run(self, start: int | None = None) -> list | None:
        """
        Takes every capture of the profile once.

        :param start: ticks_ms the captures' dt count from, taken at the
            data record's up; now if None
        :return: Captures in order, or None if the sensor or a LED failed
        :rtype: list | None
        """
        if not self.sensor.present:
            return None

        if start is None:
            start = _ticks_ms()
        captures = []
        dark = None
        for capture in self.profile.captures:
            # A capture is bounded by LED_MAX_ON_MS plus the read timeout,
            # the cycle by the sample interval, which may exceed the
            # watchdog's timeout; so the countdown restarts per capture.
            watchdog.feed()
            self.leds.wait_done()
            setpoints = self.leds.illuminate(
                capture.led,
                capture.gap_ms,
                capture.settle_ms,
                capture.delay_ms,
                capture.on_ms,
            )
            if not self.leds.wait_settled(SETTLE_TIMEOUT_MS):
                self._abort(f"{capture.ill}: no settle IRQ from the LED gate")
                return None

            dt = _ticks_diff(_ticks_ms(), start)
            gain_index = self.gains.gain(capture, dark)
            resets = self.sensor.resets
            if not self.sensor.start(gain_index, capture.atime, capture.astep):
                if self.sensor.resets != resets:
                    self._abort(f"{capture.ill}: sensor had reset, reconfigured")
                else:
                    self._abort(f"{capture.ill}: sensor did not start")
                return None

            reading = self._read(capture.exposure_ms)
            if reading is None:
                self.gains.observe(capture, None, dark)
                self._abort(f"{capture.ill}: sensor gave no reading")
                return None

            captured = {
                F_ILL: capture.ill,
                F_GATED: capture.gated,
                F_LED: setpoints,
                F_DT: dt,
                F_GAIN: gain_index,
                F_ATIME: capture.atime,
                F_ASTEP: capture.astep,
                F_RAW: reading["raw"],
                F_SAT: reading["sat"],
                F_LUX: reading["lux"],
                F_CCT: reading["cct"],
                F_CIE_X: reading["cie_x"],
                F_CIE_Y: reading["cie_y"],
            }
            self.gains.observe(capture, captured, dark)
            if capture.ill == ILL_DARK:
                dark = captured
            captures.append(captured)

        if self.profile.steady:
            # The last capture's LEDs stay on until the next cycle's first
            # capture cuts them; past the interval the PIO ends them itself.
            last = self.profile.captures[-1]
            self.leds.sustain(last.led, self.profile.sample_interval_ms)
        self.leds.wait_done()
        return captures

    def _read(self, exposure_ms: float) -> dict | None:
        """
        Waits for the sensor to be ready, then polls it for its result.

        The sensor waits out the exposure itself, or its INT edge where the
        pin is wired (see TCS3448.wait_ready); the poll after it covers a
        chip that is late or has no pin.

        :param exposure_ms: The capture's exposure
        :return: The reading, or None on timeout or bus failure
        :rtype: dict | None
        """
        self.sensor.wait_ready(exposure_ms, READ_TIMEOUT_MS)
        deadline = _ticks_add(_ticks_ms(), READ_TIMEOUT_MS)
        while True:
            reading = self.sensor.measure()
            if reading is not None:
                return reading
            if not self.sensor.present or _ticks_diff(_ticks_ms(), deadline) > 0:
                return None
            _sleep_ms(2)

    def _abort(self, reason: str) -> None:
        """
        Cuts the LEDs and says why the cycle ended.

        The LEDs go dark first: whatever the report does (card, uplink), the
        pulse must not outlive the capture it belonged to.

        :param reason: What failed
        :return: None
        """
        self.leds.off()
        if self._on_error is None:
            print("capture:", reason)
        else:
            self._on_error(reason)
