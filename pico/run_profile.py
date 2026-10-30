"""
Run profile: which captures a cycle takes, with what sensor settings and LED timing.

The run says when, the profile how: the start command of the data spec names
a profile, and the profiles live in the image, in profiles.py, keyed by name.
A profile looks like this:

    {
      "sample_interval_s": 5,
      "pwm_hz": 10000,
      "gap_ms": 20,
      "settle_ms": 20,
      "delay_ms": 0,
      "on_ms": 200,
      "captures": [
        {"ill": "dark", "led": {"nir": 0, "blue": 0, "vis": 0},
         "gain": 5, "atime": 29, "astep": 599},
        {"ill": "nir", "led": {"nir": 1.0, "blue": 0, "vis": 0},
         "gain": 5, "atime": 29, "astep": 599},
        {"ill": "blue", "led": {"nir": 0, "blue": 1.0, "vis": 0},
         "gain": 11, "atime": 29, "astep": 599,
         "gap_ms": 500, "settle_ms": 200, "delay_ms": 5, "on_ms": 0}
      ]
    }

Every capture names its illumination, the duty cycle setpoint per LED, and
the sensor's gain index and integration registers. Its timing has four
phases, in time order: gap_ms with every LED off, settle_ms with the LED on,
delay_ms with the LED off again, then the integration starts, with the LED
on for on_ms more. A capture may set any of the four; the profile's own
values are the defaults, and the config's theirs. A dark capture has no LED
phase, so its settle, delay and on are 0 and gap is its dark time. A capture
with delay_ms above 0 is gated: the LED never switches during an
integration, so it integrates in the dark, the light that lingers after its
pulse, and its on_ms is 0. The cfg of the run start record reports every
capture's timing, so what a run did stays traceable per capture.

"steady": true keeps the LEDs of the cycle's last capture on after it, until
the next cycle's first capture cuts them, a gap before it lights anything: a
test profile of dark then blue then has the blue LED on throughout, dark
only for the dark capture. It is refused for a last capture that is dark or
gated, and for a LED not rated for continuous duty (a mean duty limit below
1). The cfg of the run start record has no field for it, so only the profile
name tells it apart.

Loading validates the profile the way the spec and the hardware limits
demand, and refuses it with a ProfileError rather than let a run start with
a dark capture that is not dark, a LED pulse too short for the sensor's
exposure, or a duty that cooks the 3 W LED. No hardware is touched here, so
this module runs under CPython and the tests cover it.
"""

import profiles
from config import (
    LED_DELAY_MS,
    LED_GAP_MS,
    LED_MAX_MEAN_DUTY,
    LED_MAX_ON_MS,
    LED_ON_MS,
    LED_PWM_HZ,
    LED_SETTLE_MS,
    SAMPLE_INTERVAL,
    TCS3448_GAIN_STAGES,
    TCS3448_SMUX_CYCLES,
    TCS3448_SMUX_MODE,
)
from datenspec_const import (
    F_CAPTURE,
    F_CAPTURES,
    F_DEFAULT,
    F_DELAY_MS,
    F_GAIN_CONTROL,
    F_GAP_MS,
    F_ILL,
    F_MODE,
    F_NAMES,
    F_ON_MS,
    F_SAMPLE_INTERVAL_MS,
    F_SETTLE_MS,
    F_STAGES,
    GAIN_AMS,
    GAIN_DARK,
    GAIN_FIXED,
    ILL_BLUE,
    ILL_DARK,
    ILL_NIR,
    ILL_VIS,
    LED_BLUE,
    LED_NIR,
    LED_VIS,
)

LED_IDS = (LED_NIR, LED_BLUE, LED_VIS)
GAIN_MODES = (GAIN_FIXED, GAIN_AMS, GAIN_DARK)
ILLUMINATIONS = (ILL_DARK, ILL_NIR, ILL_BLUE, ILL_VIS)

# The capture's timing fields, in the time order of their phases, with the
# config default of each.
TIMING_KEYS = ("gap_ms", "settle_ms", "delay_ms", "on_ms")
_TIMING_DEFAULTS = (LED_GAP_MS, LED_SETTLE_MS, LED_DELAY_MS, LED_ON_MS)

# The LED a non-dark illumination has to light.
_LED_OF_ILL = {ILL_NIR: LED_NIR, ILL_BLUE: LED_BLUE, ILL_VIS: LED_VIS}

# One ADC step of the TCS3448; integration = (atime + 1) * (astep + 1) steps.
_US_PER_STEP = 2.78

# Register limits of the sensor.
_GAIN_MAX = 12
_ATIME_MAX = 255
_ASTEP_MAX = 65534

# Characters a profile name may use, the data spec's ^[a-z0-9_]+$.
_NAME_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789_"

# How much longer than the exposure a LED stays on, so the integration never
# runs into the falling edge whatever the I2C start cost.
EXPOSURE_MARGIN_MS = 10


class ProfileError(ValueError):
    """A profile that must not run, with the reason as its message."""


def integration_ms(atime: int, astep: int) -> float:
    """
    One integration cycle of the sensor at these register values.

    :param atime: ATIME register value
    :param astep: ASTEP register value
    :return: Milliseconds
    :rtype: float
    """
    return (atime + 1) * (astep + 1) * _US_PER_STEP / 1000


def exposure_ms(atime: int, astep: int, smux_mode: int = TCS3448_SMUX_MODE) -> float:
    """
    Time from starting a measurement to its data being valid.

    The sensor measures six channels per integration cycle, so the 18
    channel mode runs three cycles per measurement.

    :param atime: ATIME register value
    :param astep: ASTEP register value
    :param smux_mode: SMUX mode the sensor is configured to
    :return: Milliseconds
    :rtype: float
    """
    return integration_ms(atime, astep) * TCS3448_SMUX_CYCLES[smux_mode]


class Capture:
    """
    One capture of a cycle: an illumination, its timing and the sensor settings.

    :ivar ill: Illumination, one of ILLUMINATIONS
    :type ill: str
    :ivar led: Duty cycle setpoint per LED ID, all three present
    :type led: dict
    :ivar gain: Gain index 0 to 12
    :type gain: int
    :ivar atime: ATIME register value
    :type atime: int
    :ivar astep: ASTEP register value
    :type astep: int
    :ivar gap_ms: Every LED off before the capture begins
    :type gap_ms: int
    :ivar settle_ms: LED on before the integration starts
    :type settle_ms: int
    :ivar delay_ms: LED off between settle and the integration start; above 0
        is a gated capture
    :type delay_ms: int
    :ivar on_ms: LED on after the integration starts
    :type on_ms: int
    """

    def __init__(
        self,
        ill: str,
        led: dict,
        gain: int,
        atime: int,
        astep: int,
        gap_ms: int,
        settle_ms: int,
        delay_ms: int,
        on_ms: int,
    ) -> None:
        """
        Stores the values; validation is Profile's job.

        :param ill: Illumination
        :param led: Duty cycle setpoint per LED ID
        :param gain: Gain index
        :param atime: ATIME register value
        :param astep: ASTEP register value
        :param gap_ms: Every LED off before the capture begins
        :param settle_ms: LED on before the integration starts
        :param delay_ms: LED off before the integration starts
        :param on_ms: LED on after the integration starts
        :return: None
        """
        self.ill = ill
        self.led = led
        self.gain = gain
        self.atime = atime
        self.astep = astep
        self.gap_ms = gap_ms
        self.settle_ms = settle_ms
        self.delay_ms = delay_ms
        self.on_ms = on_ms

    @property
    def gated(self) -> bool:
        """
        Whether the LED is off during the integration, data's gated.

        :return: True for a capture with a delay before the integration
        :rtype: bool
        """
        return self.delay_ms > 0

    @property
    def exposure_ms(self) -> float:
        """
        Time the sensor needs for this capture's measurement.

        :return: Milliseconds
        :rtype: float
        """
        return exposure_ms(self.atime, self.astep)

    @property
    def pulse_ms(self) -> int:
        """
        Time a lit LED is on for this capture, what the thermal limits bound.

        :return: Milliseconds
        :rtype: int
        """
        return self.settle_ms + self.on_ms

    @property
    def duration_ms(self) -> int:
        """
        Time the capture takes from its gap to its reading.

        :return: Milliseconds, the exposure rounded up
        :rtype: int
        """
        exposure = int(self.exposure_ms) + 1
        return self.gap_ms + self.settle_ms + self.delay_ms + max(self.on_ms, exposure)

    @property
    def lit(self) -> list:
        """
        LED IDs with a duty above 0.

        :return: LED IDs
        :rtype: list
        """
        return [led_id for led_id in LED_IDS if self.led[led_id] > 0]

    def cfg(self) -> dict:
        """
        The capture's step in the run start record's cfg.capture.captures.

        :return: CaptureStep of the data spec
        :rtype: dict
        """
        return {
            F_ILL: self.ill,
            F_GAP_MS: self.gap_ms,
            F_SETTLE_MS: self.settle_ms,
            F_DELAY_MS: self.delay_ms,
            F_ON_MS: self.on_ms,
        }


class Profile:
    """
    A validated run profile.

    :ivar name: Profile name, for the log
    :type name: str
    :ivar sample_interval_s: Seconds between cycles
    :type sample_interval_s: int
    :ivar pwm_hz: LED PWM frequency
    :type pwm_hz: int
    :ivar captures: Captures in acquisition order
    :type captures: list
    :ivar gain_mode: How the gain is chosen, one of GAIN_MODES
    :type gain_mode: str
    :ivar gain_stages: Gain indices a regulated run chooses from, None if fixed
    :type gain_stages: list | None
    :ivar steady: Whether the last capture's LEDs stay on between cycles
    :type steady: bool
    """

    def __init__(
        self,
        name: str,
        sample_interval_s: int,
        pwm_hz: int,
        captures: list,
        gain_mode: str = GAIN_FIXED,
        gain_stages: list | None = None,
        steady: bool = False,
    ) -> None:
        """
        Stores the values; use from_dict() or load() to get a checked one.

        :param name: Profile name
        :param sample_interval_s: Seconds between cycles
        :param pwm_hz: LED PWM frequency
        :param captures: Capture objects in acquisition order
        :param gain_mode: How the gain is chosen, one of GAIN_MODES
        :param gain_stages: Gain indices a regulated run chooses from
        :param steady: Whether the last capture's LEDs stay on between cycles
        :return: None
        """
        self.name = name
        self.sample_interval_s = sample_interval_s
        self.pwm_hz = pwm_hz
        self.captures = captures
        self.gain_mode = gain_mode
        self.gain_stages = gain_stages
        self.steady = steady

    # =================================================================
    # Loading
    # =================================================================

    @classmethod
    def load(cls, name: str | None = None) -> "Profile":
        """
        Validates one of the profiles in the image.

        :param name: Profile name; None for the default
        :return: The profile
        :rtype: Profile
        :raises ProfileError: If the image has no such profile, or it is invalid
        """
        if name is None:
            name = profiles.DEFAULT
        if name not in profiles.PROFILES:
            raise ProfileError(f"no profile '{name}' in the image")
        return cls.from_dict(profiles.PROFILES[name], name)

    @staticmethod
    def names() -> list:
        """
        Profiles in the image, for the info record.

        :return: Profile names, sorted
        :rtype: list
        """
        return sorted(profiles.PROFILES)

    @classmethod
    def from_dict(cls, data: dict, name: str = "unnamed") -> "Profile":
        """
        Builds and validates a profile from its dict.

        :param data: Profile settings
        :param name: Profile name, ^[a-z0-9_]+$ as the data spec allows
        :return: The profile
        :rtype: Profile
        :raises ProfileError: If anything is missing, mistyped or unsafe
        """
        if not isinstance(data, dict):
            raise ProfileError("profile must be a dict")

        if (
            not isinstance(name, str)
            or not name
            or any(ch not in _NAME_CHARS for ch in name)
        ):
            raise ProfileError("name must match ^[a-z0-9_]+$")

        interval = _int(data, "sample_interval_s", SAMPLE_INTERVAL, 1)
        pwm_hz = _int(data, "pwm_hz", LED_PWM_HZ, 1000)
        if pwm_hz % 1000:
            raise ProfileError("pwm_hz must be a multiple of 1000")
        defaults = {
            key: _int(data, key, default, 0)
            for key, default in zip(TIMING_KEYS, _TIMING_DEFAULTS)
        }

        raw_captures = data.get("captures")
        if not isinstance(raw_captures, list) or not raw_captures:
            raise ProfileError("captures must be a non-empty list")

        captures = [_capture(raw, i, defaults) for i, raw in enumerate(raw_captures)]
        gain_mode, gain_stages = _gain_control(data.get(F_GAIN_CONTROL))
        steady = data.get("steady", False)
        if not isinstance(steady, bool):
            raise ProfileError("steady must be true or false")
        profile = cls(name, interval, pwm_hz, captures, gain_mode, gain_stages, steady)
        profile._check()
        return profile

    def _check(self) -> None:
        """
        Enforces the rules across captures.

        :return: None
        :raises ProfileError: On the first rule broken
        """
        # A dark subtracts exactly only at the gain and integration of the
        # captures it serves, so a cycle may hold one per setting; gated
        # captures are lit and never stand in for one.
        if not any(c.ill == ILL_DARK for c in self.captures):
            raise ProfileError("at least one dark capture is required")

        if self.gain_mode != GAIN_FIXED:
            for i, c in enumerate(self.captures):
                if c.gain not in self.gain_stages:
                    raise ProfileError(
                        f"capture {i}: gain {c.gain} is not one of the stages "
                        f"{self.gain_stages}; a regulated capture starts on a stage"
                    )
        # The prediction reads the most recent dark capture before each lit
        # one, so the first capture has to be a dark.
        if self.gain_mode == GAIN_DARK and self.captures[0].ill != ILL_DARK:
            raise ProfileError("gain_control dark needs the dark capture first")

        cycle_ms = 0
        on_ms = {led_id: 0.0 for led_id in LED_IDS}
        for i, c in enumerate(self.captures):
            cycle_ms += c.duration_ms
            for led_id in c.lit:
                if c.pulse_ms > LED_MAX_ON_MS[led_id]:
                    raise ProfileError(
                        f"capture {i}: {led_id} on for {c.pulse_ms} ms, "
                        f"limit {LED_MAX_ON_MS[led_id]} ms"
                    )
                on_ms[led_id] += c.pulse_ms * c.led[led_id]

        if cycle_ms > self.sample_interval_s * 1000:
            raise ProfileError(
                f"captures take {cycle_ms} ms, longer than the "
                f"{self.sample_interval_s} s sample interval"
            )

        if self.steady:
            last = self.captures[-1]
            if last.ill == ILL_DARK:
                raise ProfileError("steady needs a lit last capture to keep on")
            if last.gated:
                raise ProfileError("steady needs an ungated last capture to keep on")
            # On between cycles is past any single pulse limit, so only a
            # LED rated for continuous duty may stay on.
            for led_id in last.lit:
                if LED_MAX_MEAN_DUTY[led_id] < 1:
                    raise ProfileError(
                        f"steady: {led_id} is not rated for continuous duty, "
                        f"mean duty limit {LED_MAX_MEAN_DUTY[led_id]}"
                    )
                steady_ms = self.sample_interval_s * 1000 - cycle_ms
                on_ms[led_id] += steady_ms * last.led[led_id]

        for led_id in LED_IDS:
            mean = on_ms[led_id] / (self.sample_interval_s * 1000)
            if mean > LED_MAX_MEAN_DUTY[led_id]:
                raise ProfileError(
                    f"{led_id}: mean duty {mean:.3f} over the interval, "
                    f"limit {LED_MAX_MEAN_DUTY[led_id]}"
                )

    # =================================================================
    # Reporting
    # =================================================================

    @property
    def sequence(self) -> list:
        """
        Illuminations in capture order.

        :return: Illumination per capture
        :rtype: list
        """
        return [c.ill for c in self.captures]

    @property
    def sample_interval_ms(self) -> int:
        """
        Time between cycles, as the data spec carries it.

        :return: Milliseconds
        :rtype: int
        """
        return self.sample_interval_s * 1000

    def cfg(self) -> dict:
        """
        The cfg field of the run start record: the settings as resolved.

        :return: RunConfig of the data spec
        :rtype: dict
        """
        return {
            F_SAMPLE_INTERVAL_MS: self.sample_interval_ms,
            F_CAPTURE: {
                F_CAPTURES: [c.cfg() for c in self.captures],
                F_GAIN_CONTROL: {
                    F_MODE: self.gain_mode,
                    F_STAGES: (
                        list(self.gain_stages) if self.gain_stages is not None else None
                    ),
                },
            },
        }


def profiles_info() -> dict:
    """
    The profiles group of the info record: what a start command can name.

    The settings themselves are not repeated there; a run's cfg carries the
    ones it measures with.

    :return: InfoProfiles of the data spec
    :rtype: dict
    """
    return {F_NAMES: Profile.names(), F_DEFAULT: profiles.DEFAULT}


def _int(data: dict, key: str, default: int, minimum: int) -> int:
    """
    Reads an optional integer field.

    :param data: JSON object
    :param key: Field name
    :param default: Value if the field is absent
    :param minimum: Smallest value allowed
    :return: The value
    :rtype: int
    :raises ProfileError: If the field is not an integer or too small
    """
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProfileError(f"{key} must be an integer")
    if value < minimum:
        raise ProfileError(f"{key} must be at least {minimum}")
    return value


def _capture(raw: dict, index: int, defaults: dict) -> Capture:
    """
    Builds and validates one capture.

    :param raw: Its JSON object
    :param index: Position in the list, for the error message
    :param defaults: The profile's timing per key of TIMING_KEYS
    :return: The capture
    :rtype: Capture
    :raises ProfileError: If anything is missing, mistyped or unsafe
    """
    where = f"capture {index}"
    if not isinstance(raw, dict):
        raise ProfileError(f"{where}: must be a JSON object")

    ill = raw.get("ill")
    if ill not in ILLUMINATIONS:
        raise ProfileError(f"{where}: ill must be one of {ILLUMINATIONS}")

    led_raw = raw.get("led")
    if not isinstance(led_raw, dict) or set(led_raw) != set(LED_IDS):
        raise ProfileError(f"{where}: led needs exactly the keys {LED_IDS}")
    led = {}
    for led_id in LED_IDS:
        duty = led_raw[led_id]
        if isinstance(duty, bool) or not isinstance(duty, (int, float)):
            raise ProfileError(f"{where}: led.{led_id} must be a number")
        if not 0 <= duty <= 1:
            raise ProfileError(f"{where}: led.{led_id} must be within 0 and 1")
        led[led_id] = float(duty)

    if ill == ILL_DARK:
        if any(led.values()):
            raise ProfileError(f"{where}: a dark capture has every led at 0")
    elif led[_LED_OF_ILL[ill]] <= 0:
        raise ProfileError(f"{where}: ill {ill} needs led.{_LED_OF_ILL[ill]} above 0")

    gain = _required_int(raw, "gain", where, 0, _GAIN_MAX)
    atime = _required_int(raw, "atime", where, 0, _ATIME_MAX)
    astep = _required_int(raw, "astep", where, 0, _ASTEP_MAX)

    # A dark capture has no LED phase, whatever the profile's defaults say;
    # only a value it sets itself can contradict that.
    timing = {}
    for key in TIMING_KEYS:
        if key in raw:
            value = raw[key]
            if isinstance(value, bool) or not isinstance(value, int):
                raise ProfileError(f"{where}: {key} must be an integer")
            if value < 0:
                raise ProfileError(f"{where}: {key} must be at least 0")
            timing[key] = value
        elif ill == ILL_DARK and key != "gap_ms":
            timing[key] = 0
        else:
            timing[key] = defaults[key]

    capture = Capture(ill, led, gain, atime, astep, *(timing[k] for k in TIMING_KEYS))
    if ill == ILL_DARK:
        if capture.settle_ms or capture.delay_ms or capture.on_ms:
            raise ProfileError(
                f"{where}: a dark capture has no LED phase, its settle_ms, "
                "delay_ms and on_ms are 0"
            )
        return capture

    if capture.gated:
        # The LED never switches during an integration: a gated capture
        # integrates entirely in the dark, after its pulse.
        if capture.settle_ms == 0:
            raise ProfileError(f"{where}: a gated capture needs settle_ms above 0")
        if capture.on_ms:
            raise ProfileError(
                f"{where}: a gated capture has on_ms 0, the LED is off while "
                "the sensor integrates"
            )
        return capture

    if capture.settle_ms == 0:
        raise ProfileError(f"{where}: a lit capture needs settle_ms above 0")
    needed = capture.exposure_ms + EXPOSURE_MARGIN_MS
    if capture.on_ms < needed:
        raise ProfileError(
            f"{where}: on_ms {capture.on_ms} is shorter than the exposure of "
            f"{capture.exposure_ms:.1f} ms plus {EXPOSURE_MARGIN_MS} ms margin"
        )
    return capture


def _gain_control(raw) -> tuple:
    """
    Reads the profile's gain_control, fixed if it has none.

    {"mode": "fixed"} keeps the gain each capture names. {"mode": "ams"} and
    {"mode": "dark"} regulate it, choosing from "stages", which default to
    every calibrated stage of config and may only name those.

    :param raw: The profile's gain_control, or None
    :return: (mode, stages); stages None for fixed
    :rtype: tuple
    :raises ProfileError: On an unknown mode or stages that are not allowed
    """
    if raw is None:
        return GAIN_FIXED, None
    if not isinstance(raw, dict):
        raise ProfileError("gain_control must be an object")
    mode = raw.get(F_MODE)
    if mode not in GAIN_MODES:
        raise ProfileError(f"gain_control.mode must be one of {GAIN_MODES}")
    stages = raw.get(F_STAGES)
    if mode == GAIN_FIXED:
        if stages is not None:
            raise ProfileError("gain_control.stages must be null for fixed")
        return GAIN_FIXED, None

    if stages is None:
        stages = list(TCS3448_GAIN_STAGES)
    if (
        not isinstance(stages, list)
        or len(stages) < 2
        or any(isinstance(s, bool) or not isinstance(s, int) for s in stages)
    ):
        raise ProfileError("gain_control.stages must be a list of at least two gains")
    if any(a >= b for a, b in zip(stages, stages[1:])):
        raise ProfileError("gain_control.stages must be strictly ascending")
    if any(s not in TCS3448_GAIN_STAGES for s in stages):
        raise ProfileError(
            f"gain_control.stages may only use the calibrated {TCS3448_GAIN_STAGES}"
        )
    return mode, stages


def _required_int(data: dict, key: str, where: str, lo: int, hi: int) -> int:
    """
    Reads a mandatory integer field within a range.

    :param data: JSON object
    :param key: Field name
    :param where: Prefix for the error message
    :param lo: Smallest value allowed
    :param hi: Largest value allowed
    :return: The value
    :rtype: int
    :raises ProfileError: If the field is absent, not an integer or out of range
    """
    if key not in data:
        raise ProfileError(f"{where}: {key} is required")
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProfileError(f"{where}: {key} must be an integer")
    if not lo <= value <= hi:
        raise ProfileError(f"{where}: {key} must be within {lo} and {hi}")
    return value
