"""
Gain control of the TCS3448: three strategies a run can measure with.

The profile's gain_control picks one, and the run start record reports it in
cfg.capture.gain_control, so the analysis can compare runs by strategy:

- fixed: every capture uses the gain its profile names. The reference.
- ams: the auto-gain of ams AN001051, applied per illumination from one cycle
  to the next instead of by repeated measurements within one: a saturated
  reading halves the stage, a reading below the window moves halfway up, and a
  reading inside it or just above is scaled to the highest stage that keeps
  its peak below the upper bound.
- dark: the most recent dark capture before each lit capture predicts it.
  What the LED adds is stable from one cycle to the next, the ambient light is
  not, and the dark capture has just measured it. So each lit capture gets the
  highest stage whose predicted peak (ambient now plus the LED's share from the
  last cycle) stays below the target. A saturated dark capture means bright
  ambient light of unknown size, so the lit captures drop to the lowest stage.
  Without a share yet, after a saturated lit capture, or for the dark capture
  itself, it falls back to the ams rule.

The stages are the calibrated ones of config, at most three. Gains change
only between captures, never during one, and the gain a capture used is what
its record reports, so a regulated series stays interpretable.

The arithmetic uses the nominal gain factors (0.5 * 2**index). The real ones
differ per stage and channel; correcting them is the analysis' job, with the
per-channel correction measured for exactly these stages.

No hardware is touched here, so this module runs under CPython and the tests
cover it.
"""

from config import TCS3448_GAIN_PREDICT_TARGET, TCS3448_GAIN_WINDOW
from datenspec_const import (
    F_ASTEP,
    F_ATIME,
    F_GAIN,
    F_RAW,
    F_SAT,
    GAIN_AMS,
    GAIN_DARK,
    GAIN_FIXED,
    ILL_DARK,
)
from run_profile import integration_ms

# The 16 bit ADC caps full scale whatever the integration time.
_MAX_COUNTS = 65535


def gain_factor(index: int) -> float:
    """
    Nominal amplification of a gain index.

    :param index: Gain index 0 to 12
    :return: Factor 0.5 to 2048
    :rtype: float
    """
    return 0.5 * (1 << index)


def full_scale(atime: int, astep: int) -> int:
    """
    Highest count a channel can reach at these integration settings.

    :param atime: ATIME register value
    :param astep: ASTEP register value
    :return: Counts
    :rtype: int
    """
    return min(_MAX_COUNTS, (atime + 1) * (astep + 1))


def peak(raw: dict) -> int:
    """
    Highest count over the channels a reading has.

    :param raw: The reading's raw counts; vis_2 and vis_3 may be None
    :return: Counts
    :rtype: int
    """
    return max(value for value in raw.values() if value is not None)


def _scale(gain: int, atime: int, astep: int) -> float:
    # Counts per unit of light: what raw counts are divided by to compare
    # readings taken with different gains and integration times.
    return gain_factor(gain) * integration_ms(atime, astep)


class FixedGain:
    """Every capture at the gain its profile names."""

    mode = GAIN_FIXED

    def gain(self, capture, dark: dict | None) -> int:
        """
        The gain for a capture.

        :param capture: The profile's capture
        :param dark: This cycle's dark reading, unused
        :return: Gain index
        :rtype: int
        """
        return capture.gain

    def observe(self, capture, reading: dict | None, dark: dict | None) -> None:
        """Takes note of a reading; nothing to learn for a fixed gain."""


class AmsGain:
    """
    The ams AN001051 auto-gain, one step per cycle and illumination.

    :ivar stages: Gain indices to choose from, ascending
    :type stages: list
    """

    mode = GAIN_AMS

    def __init__(self, stages: list, window: tuple = TCS3448_GAIN_WINDOW) -> None:
        """
        Starts every illumination on the stage its capture names.

        :param stages: Gain indices to choose from, ascending
        :param window: Lower and upper bound of the target range, as fractions
            of full scale
        :return: None
        """
        self.stages = list(stages)
        self._low, self._high = window
        self._pos: dict = {}
        # Per illumination, the lowest stage that saturated since the last
        # reading inside the window: the upward search does not go back there.
        self._saturated: dict = {}

    def position(self, capture) -> int:
        """
        The stage position an illumination is on now.

        :param capture: The profile's capture
        :return: Index into stages
        :rtype: int
        """
        pos = self._pos.get(capture.ill)
        if pos is None:
            pos = self.stages.index(capture.gain)
            self._pos[capture.ill] = pos
        return pos

    def set_position(self, capture, pos: int) -> None:
        """
        Moves an illumination to a stage, for a strategy that chose it.

        :param capture: The profile's capture
        :param pos: Index into stages
        :return: None
        """
        self._pos[capture.ill] = pos

    def gain(self, capture, dark: dict | None) -> int:
        """
        The gain for a capture.

        :param capture: The profile's capture
        :param dark: This cycle's dark reading, unused
        :return: Gain index
        :rtype: int
        """
        return self.stages[self.position(capture)]

    def observe(self, capture, reading: dict | None, dark: dict | None) -> None:
        """
        Picks the stage of the illumination's next capture from this reading.

        :param capture: The profile's capture
        :param reading: Its reading, None if it failed
        :param dark: This cycle's dark reading, unused
        :return: None
        """
        if reading is None or reading[F_GAIN] not in self.stages:
            return
        ill = capture.ill
        pos = self.stages.index(reading[F_GAIN])
        top = len(self.stages) - 1
        limit = self._saturated.get(ill, top + 1)

        if reading[F_SAT]:
            # Step 3: saturated, so the true value is unknown; halve the stage.
            self._saturated[ill] = min(limit, pos)
            self._pos[ill] = pos // 2
            return

        fs = full_scale(reading[F_ATIME], reading[F_ASTEP])
        counts = peak(reading[F_RAW])
        if counts < self._low * fs:
            # Step 4: in the noise; halfway up, short of a stage that saturated.
            up = (pos + top + 1) // 2
            if up == pos:
                up += 1
            self._pos[ill] = min(up, limit - 1, top)
            return

        # Section 2.2: the highest stage whose scaled peak stays below the
        # upper bound. Inside the window that is the stage it is on.
        if counts <= self._high * fs:
            self._saturated.pop(ill, None)
        self._pos[ill] = _highest_below(self.stages, pos, counts, self._high * fs)


def _highest_below(stages: list, pos: int, counts: float, limit: float) -> int:
    """
    The highest stage at which a peak, rescaled from its stage, stays at limit.

    :param stages: Gain indices, ascending
    :param pos: Stage the peak was measured on
    :param counts: The peak
    :param limit: Highest acceptable peak
    :return: Index into stages; 0 if even the lowest exceeds limit
    :rtype: int
    """
    measured = gain_factor(stages[pos])
    best = 0
    for i, stage in enumerate(stages):
        if counts * gain_factor(stage) / measured <= limit:
            best = i
    return best


class DarkGain:
    """
    Each lit capture's gain predicted from the most recent dark before it.

    :ivar stages: Gain indices to choose from, ascending
    :type stages: list
    """

    mode = GAIN_DARK

    def __init__(
        self,
        stages: list,
        target: float = TCS3448_GAIN_PREDICT_TARGET,
        window: tuple = TCS3448_GAIN_WINDOW,
    ) -> None:
        """
        Starts without any LED share, so the first cycle runs on the ams rule.

        :param stages: Gain indices to choose from, ascending
        :param target: Highest predicted peak, as a fraction of full scale
        :param window: The ams window of the fallback
        :return: None
        """
        self.stages = list(stages)
        self._target = target
        self._ams = AmsGain(stages, window)
        # Per lit illumination: what its LED adds per channel, in counts per
        # unit of gain and integration time, from its last unsaturated capture.
        self._share: dict = {}

    def gain(self, capture, dark: dict | None) -> int:
        """
        The gain for a capture.

        :param capture: The profile's capture
        :param dark: This cycle's dark reading, None before it is taken
        :return: Gain index
        :rtype: int
        """
        share = self._share.get(capture.ill)
        if capture.ill == ILL_DARK or dark is None:
            return self._ams.gain(capture, dark)
        if dark[F_SAT]:
            # The ambient light alone fills the scale at the dark's gain: the
            # one safe stage for a lit capture on top of it is the lowest.
            self._ams.set_position(capture, 0)
            return self.stages[0]
        if share is None:
            return self._ams.gain(capture, dark)

        dark_scale = _scale(dark[F_GAIN], dark[F_ATIME], dark[F_ASTEP])
        limit = self._target * full_scale(capture.atime, capture.astep)
        best = 0
        for i, stage in enumerate(self.stages):
            scale = _scale(stage, capture.atime, capture.astep)
            predicted = max(
                (dark[F_RAW][ch] / dark_scale + share[ch]) * scale
                for ch in share
                if dark[F_RAW].get(ch) is not None
            )
            if predicted <= limit:
                best = i
        # The fallback continues from here should the prediction drop out.
        self._ams.set_position(capture, best)
        return self.stages[best]

    def observe(self, capture, reading: dict | None, dark: dict | None) -> None:
        """
        Learns the LED's share from a lit reading; keeps the fallback current.

        :param capture: The profile's capture
        :param reading: Its reading, None if it failed
        :param dark: This cycle's dark reading
        :return: None
        """
        self._ams.observe(capture, reading, dark)
        if capture.ill == ILL_DARK:
            return
        if reading is None or reading[F_SAT] or dark is None or dark[F_SAT]:
            # A saturated count says nothing about the share; relearn it.
            self._share.pop(capture.ill, None)
            return

        lit_scale = _scale(reading[F_GAIN], reading[F_ATIME], reading[F_ASTEP])
        dark_scale = _scale(dark[F_GAIN], dark[F_ATIME], dark[F_ASTEP])
        self._share[capture.ill] = {
            ch: max(0.0, value / lit_scale - dark[F_RAW][ch] / dark_scale)
            for ch, value in reading[F_RAW].items()
            if value is not None and dark[F_RAW].get(ch) is not None
        }


def for_profile(profile):
    """
    The gain control a profile asks for, fresh for its run.

    :param profile: The run's profile
    :return: FixedGain, AmsGain or DarkGain
    """
    if profile.gain_mode == GAIN_AMS:
        return AmsGain(profile.gain_stages)
    if profile.gain_mode == GAIN_DARK:
        return DarkGain(profile.gain_stages)
    return FixedGain()
