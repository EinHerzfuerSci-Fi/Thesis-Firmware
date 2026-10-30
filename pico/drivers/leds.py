"""
Gate and PWM driver for the illumination LEDs, timed by PIO state machines.

A spectral capture needs a LED on, at a set brightness, for a known time
before the TCS3448 starts integrating, and off again a known time after,
with known dark time around it, as light lingers after a LED switches off.
Done from Python every edge drifts by however long the WLAN driver or the
garbage collector held the interpreter, milliseconds on the Pico 2 W. One
PIO state machine per LED generates the PWM and counts the phases in
hardware instead, so the edges land where the profile says and the duty in
the record is what the pin actually did.

Per capture a lit channel takes five words from its FIFO, the phases in
time order:

1. the PWM period: high cycles in bits 0 to 14, the pin level of the low
   phase in bit 15 (0, or 1 for a duty of 1.0), low cycles in 16 to 31,
2. the gap: state machine cycles with the pin low before the pulse,
3. the number of PWM periods of the settle phase, the pulse before the
   integration,
4. the delay: state machine cycles with the pin low after the settle phase,
5. the number of PWM periods of the hold phase, the pulse after the
   integration starts.

After the delay the state machine raises its IRQ, the cue to start the
integration. A delay of 0 cycles puts the IRQ right behind the settle phase,
the pulse running on into the integration; a longer one is a gated capture,
whose hold phase is 0 periods: the pin stays low and the sensor integrates
what lingers after the pulse. After the hold phase the pin is driven low,
whatever the level bit said, and the state machine blocks on the next word,
so off is the resting state in hardware: a Python crash mid-pulse cannot
leave a LED on. A dark capture sends nothing.

Wiring: the configured pins carry a logic level to the LED stages. The pads
are switched to their 12 mA drive, the most a RP2350 GPIO delivers.
"""

import time

import rp2  # type: ignore[import-untyped]
from config import LED_PEAK_NM, LED_PIN_ID, LED_PIO_HZ, LED_PWM_HZ, LED_SM_ID
from machine import Pin, mem32
from micropython import const

# MicroPython-only; CPython's typeshed, which mypy reads for time, lacks them.
_ticks_ms = time.ticks_ms  # type: ignore[attr-defined]
_ticks_add = time.ticks_add  # type: ignore[attr-defined]
_ticks_diff = time.ticks_diff  # type: ignore[attr-defined]
_sleep_ms = time.sleep_ms  # type: ignore[attr-defined]

# Reported in the info record as pio.prog. Bump it whenever the program or
# the layout of its FIFO words changes.
PROG = "led_pwm_gate/3"

# Pad control block (PADS_BANK0 in the RP2350 datasheet): a bank-wide
# register, then one 32 bit register per GPIO. Drive strength sits in bits
# 5:4 with 0 = 2 mA, 1 = 4 mA (reset value), 2 = 8 mA and 3 = 12 mA. The
# rp2 port's Pin has no drive argument, so the bits are set by hand. Not a
# const(): the address exceeds a MicroPython small int on this core.
_PADS_BANK0_BASE = 0x40038000
_PAD_DRIVE_MASK = const(0x30)
_PAD_DRIVE_12MA = const(0x30)

# State machines per PIO block; the id space is PIO0 first, then PIO1, PIO2.
_SM_PER_PIO = const(4)

# Cycles the gate program spends outside the two countdown loops of a PWM
# period, fixed by the instructions around them: the pin is high for the
# high countdown plus 2 cycles and at the low level for the low countdown
# plus 6. They come off the countdowns so a period is exactly
# pio_hz / pwm_hz cycles.
_HIGH_OVERHEAD = const(2)
_LOW_OVERHEAD = const(6)
_PERIOD_OVERHEAD = const(8)

# The high countdown is a 15 bit field of the period word, the low one 16 bit;
# bit 15 between them is the level of the low phase.
_MAX_HIGH_COUNT = const(0x7FFF)
_LEVEL_BIT = const(1 << 15)

# A dark phase runs its countdown plus this many cycles of the instructions
# around it, 0.3 us at 10 MHz, which the word does not correct for.
_DARK_OVERHEAD = const(3)

# Words per pulse, and the depth of the joined TX FIFO they are queued into.
WORDS_PER_PULSE = const(5)
_FIFO_DEPTH = const(8)


def set_drive_12ma(gpio: int) -> None:
    """
    Switches one pad to its strongest output drive.

    Pin() and StateMachine() leave this field alone, so it survives handing
    the pin over to the PIO. Only a reset puts it back to 4 mA.

    :param gpio: GPIO number
    :return: None
    """
    addr = _PADS_BANK0_BASE + 4 + 4 * gpio
    mem32[addr] = (mem32[addr] & ~_PAD_DRIVE_MASK) | _PAD_DRIVE_12MA


# =====================================================================
# Timing arithmetic
# =====================================================================
# Pure functions, so the host tests can pin the FIFO words down.


def period_cycles(pio_hz: int, pwm_hz: int) -> int:
    """
    Cycles of the gate program per PWM period.

    :param pio_hz: State machine clock
    :param pwm_hz: PWM frequency
    :return: Cycles per period
    :rtype: int
    :raises ValueError: If the PWM does not divide the clock, is not a
        multiple of 1000, or a period does not fit the countdowns
    """
    if pwm_hz <= 0 or pio_hz % pwm_hz:
        raise ValueError("pwm_hz must divide the state machine clock")
    if pwm_hz % 1000:
        raise ValueError("pwm_hz must be a multiple of 1000")
    period = pio_hz // pwm_hz
    if not _PERIOD_OVERHEAD < period <= _MAX_HIGH_COUNT + _PERIOD_OVERHEAD:
        raise ValueError("PWM period out of range for the gate program")
    return period


def pwm_word(duty: float, period: int) -> tuple:
    """
    Encodes a duty cycle as the period word and tells what the pin will do.

    The pin cannot be high for fewer than 2 cycles or low for fewer than 6,
    the overhead of the loop around the countdowns, so a duty below 1 is
    clamped to that range: 0.2 to 99.4 percent at 1000 cycles per period. A
    duty of 1 sets the level bit instead, which holds the pin high through
    the low phase too, so full on is a steady level and reported as 1.0.

    :param duty: Requested duty cycle, above 0 and up to 1
    :param period: Cycles per period, from period_cycles()
    :return: The FIFO word and the duty the hardware will run
    :rtype: tuple
    """
    if duty >= 1:
        high = period - _LOW_OVERHEAD
        level, actual = _LEVEL_BIT, 1.0
    else:
        high = round(duty * period)
        high = min(max(high, _HIGH_OVERHEAD), period - _LOW_OVERHEAD)
        level, actual = 0, high / period
    low = period - high
    word = (high - _HIGH_OVERHEAD) | level | ((low - _LOW_OVERHEAD) << 16)
    return word, actual


def phase_word(ms: int, pwm_hz: int) -> int:
    """
    Encodes a lit phase as its number of PWM periods, 0 for no phase.

    :param ms: Phase length in milliseconds
    :param pwm_hz: PWM frequency, a multiple of 1000
    :return: The FIFO word
    :rtype: int
    :raises ValueError: If the phase is negative
    """
    if ms < 0:
        raise ValueError("phase shorter than nothing")
    return ms * pwm_hz // 1000


def dark_word(ms: int, pio_hz: int) -> int:
    """
    Encodes a dark phase as the state machine cycles it counts down.

    The countdown loop takes one cycle per count and runs the count plus
    one times, so the word is one less than the cycles, and 0 ms is the
    shortest dark phase the program has, a few cycles.

    :param ms: Phase length in milliseconds
    :param pio_hz: State machine clock
    :return: The FIFO word
    :rtype: int
    :raises ValueError: If the phase is negative or exceeds the counter
    """
    if ms < 0:
        raise ValueError("phase shorter than nothing")
    cycles = ms * pio_hz // 1000
    if cycles > 0xFFFFFFFF:
        raise ValueError("dark phase exceeds the 32 bit countdown")
    return max(cycles - 1, 0)


def describe(pwm_hz: int, pins: dict = LED_PIN_ID, pio_hz: int = LED_PIO_HZ) -> dict:
    """
    The leds, pio and pwm fields of the info record.

    A function rather than only a method of Leds: info goes out at boot,
    before a run has brought the driver up, and touching no hardware it
    also runs on the host.

    pwm.sync is False: the PWM runs free against the integration window,
    which at 10 kHz and 50 ms integrations is 500 periods per window and
    an error below 0.2 percent from the partial periods at its edges.

    :param pwm_hz: PWM frequency
    :param pins: GPIO number per LED ID
    :param pio_hz: State machine clock
    :return: Fragment for the info record
    :rtype: dict
    """
    return {
        "leds": [
            {"id": led_id, "peak_nm": LED_PEAK_NM.get(led_id), "pin": pin_id}
            for led_id, pin_id in pins.items()
        ],
        "pio": {"hz": pio_hz, "prog": PROG},
        "pwm": {"hz": pwm_hz, "sync": False},
    }


# =====================================================================
# PIO program
# =====================================================================


# The pin is the set, out and side-set pin at once: set drives the high
# phase, out writes the level bit for the low phase, and side-set drops the
# pin at the start of a dark phase in the same instruction that starts the
# countdown, which keeps the program inside the 32 instruction memory. The
# TX FIFO is joined to 8 words so a pulse's five words and a steady pulse
# queued behind them never block the caller.
@rp2.asm_pio(
    set_init=rp2.PIO.OUT_LOW,
    out_init=rp2.PIO.OUT_LOW,
    sideset_init=rp2.PIO.OUT_LOW,
    out_shiftdir=rp2.PIO.SHIFT_RIGHT,
    fifo_join=rp2.PIO.JOIN_TX,
)
def _led_pwm_gate():
    pull(block).side(0)  # word 1: high cycles | level << 15 | low cycles << 16
    mov(isr, osr)  # kept for the whole capture
    pull(block)  # word 2: gap cycles - 1
    mov(x, osr)
    label("gap")
    jmp(x_dec, "gap")
    pull(block)  # word 3: settle periods
    mov(y, osr)
    label("settle")
    jmp(not_y, "settled")
    mov(osr, isr)
    out(x, 15)
    set(pins, 1)
    label("settle_on")
    jmp(x_dec, "settle_on")
    out(pins, 1)  # low phase: 0, or 1 for full on
    out(x, 16)
    label("settle_off")
    jmp(x_dec, "settle_off")
    jmp(y_dec, "settle")
    label("settled")
    pull(block)  # word 4: delay cycles - 1
    mov(x, osr).side(0)  # off even after full on
    label("delay")
    jmp(x_dec, "delay")
    irq(rel(0))  # the CPU may start the integration
    pull(block)  # word 5: hold periods
    mov(y, osr)
    label("hold")
    jmp(not_y, "done")
    mov(osr, isr)
    out(x, 15)
    set(pins, 1)
    label("hold_on")
    jmp(x_dec, "hold_on")
    out(pins, 1)
    out(x, 16)
    label("hold_off")
    jmp(x_dec, "hold_off")
    jmp(y_dec, "hold")
    label("done")
    set(pins, 0)  # off even after full on; wraps to the next capture


# =====================================================================
# Channels
# =====================================================================


class LedChannel:
    """
    One LED on one PIO state machine.

    :ivar led_id: LED ID from the data spec
    :type led_id: str
    :ivar pin_id: GPIO number the LED stage is wired to
    :type pin_id: int
    :ivar settled: True once the latest pulse has passed its delay phase
    :type settled: bool
    """

    def __init__(self, led_id: str, pin_id: int, sm_id: int, pio_hz: int) -> None:
        """
        Claims the pin and the state machine and loads the gate program.

        :param led_id: LED ID from the data spec
        :param pin_id: GPIO number
        :param sm_id: State machine id, 0 to 11 on the RP2350
        :param pio_hz: State machine clock
        :return: None
        """
        Pin(pin_id, Pin.OUT, value=0)
        set_drive_12ma(pin_id)

        self.led_id = led_id
        self.pin_id = pin_id
        self.settled = False
        self._sm_id = sm_id
        self._pio_hz = pio_hz
        self._sm = rp2.StateMachine(sm_id, _led_pwm_gate, **self._sm_args())
        self._sm.irq(self._on_settled)
        self._sm.active(1)

    def _sm_args(self) -> dict:
        """
        The state machine's clock and pin mapping, for init and re-init.

        :return: Keyword arguments of rp2.StateMachine
        :rtype: dict
        """
        pin = Pin(self.pin_id)
        return {
            "freq": self._pio_hz,
            "set_base": pin,
            "out_base": pin,
            "sideset_base": pin,
        }

    def _on_settled(self, _sm) -> None:
        """
        Runs as a soft IRQ when the state machine ends the delay phase.

        Only sets the flag; the I2C work that follows belongs in the main
        loop, not in an interrupt.

        :param _sm: The state machine, passed by MicroPython and unused
        :return: None
        """
        self.settled = True

    def pulse(self, period: int, gap: int, settle: int, delay: int, hold: int) -> None:
        """
        Queues one pulse. Returns at once; the state machine does the rest.

        :param period: Period word from pwm_word()
        :param gap: Gap word from dark_word()
        :param settle: Settle phase word from phase_word()
        :param delay: Delay word from dark_word()
        :param hold: Hold phase word from phase_word()
        :return: None
        """
        self.settled = False
        self._sm.put(period)
        self._sm.put(gap)
        self._sm.put(settle)
        self._sm.put(delay)
        self._sm.put(hold)

    def off(self) -> None:
        """
        Cuts a running pulse and drops the pin, discarding queued words.

        restart() alone would leave the FIFO intact and the state machine
        would pick the next word straight up; init() clears the FIFOs too.

        :return: None
        """
        self._sm.active(0)
        self._sm.init(_led_pwm_gate, **self._sm_args())
        self._sm.exec("set(pins, 0)")
        self._sm.irq(self._on_settled)
        self.settled = False
        self._sm.active(1)

    def deinit(self) -> None:
        """
        Stops the state machine and frees its instruction memory.

        Needed when the driver is created again without a reset in between,
        as a script rerun from the editor does: every load copies the program
        into the PIO's 32 instruction memory, and the second copy fails with
        ENOMEM.

        :return: None
        """
        self._sm.active(0)
        self._sm.irq(None)
        try:
            rp2.PIO(self._sm_id // _SM_PER_PIO).remove_program(_led_pwm_gate)
        except ValueError:
            pass  # already removed by a sibling channel


class Leds:
    """
    The illumination LEDs as the capture cycle sees them.

    :ivar pio_hz: State machine clock
    :type pio_hz: int
    :ivar pwm_hz: PWM frequency
    :type pwm_hz: int
    """

    def __init__(
        self,
        pins: dict = LED_PIN_ID,
        sm_ids: dict = LED_SM_ID,
        pio_hz: int = LED_PIO_HZ,
        pwm_hz: int = LED_PWM_HZ,
    ) -> None:
        """
        Brings up one channel per configured LED.

        :param pins: GPIO number per LED ID
        :param sm_ids: State machine id per LED ID
        :param pio_hz: State machine clock
        :param pwm_hz: PWM frequency
        :return: None
        :raises ValueError: If the PWM frequency does not fit the program
        """
        self.pio_hz = pio_hz
        self.pwm_hz = pwm_hz
        self._period = period_cycles(pio_hz, pwm_hz)
        self._channels: dict = {}
        for led_id, pin_id in pins.items():
            self._channels[led_id] = LedChannel(led_id, pin_id, sm_ids[led_id], pio_hz)
        self._lit: list = []
        self._steady: list = []
        self._settle_at = None
        self._done_at = None

    # =================================================================
    # Captures
    # =================================================================

    def illuminate(
        self, led: dict, gap_ms: int, settle_ms: int, delay_ms: int, on_ms: int
    ) -> dict:
        """
        Starts one capture's illumination on every LED with a duty above 0.

        Returns at once. Call wait_settled() before starting the sensor and
        wait_done() before the next illumination, so captures never overlap
        and a dark capture really is dark. A steady light left on by
        sustain() is cut first, for the same reason, and the gap then
        separates it from the capture like any pulse before.

        :param led: Duty cycle setpoint per LED ID; missing IDs count as 0
        :param gap_ms: Every LED off before the pulse
        :param settle_ms: LED on time before the IRQ
        :param delay_ms: LED off time between the settle phase and the IRQ
        :param on_ms: LED on time after the IRQ
        :return: Duty per LED ID as the hardware will run it, for the record
        :rtype: dict
        :raises ValueError: If a phase is negative
        """
        gap = dark_word(gap_ms, self.pio_hz)
        settle = phase_word(settle_ms, self.pwm_hz)
        delay = dark_word(delay_ms, self.pio_hz)
        hold = phase_word(on_ms, self.pwm_hz)
        for channel in self._steady:
            channel.off()
        self._steady = []

        now = _ticks_ms()
        setpoints = {}
        lit = []
        for led_id, channel in self._channels.items():
            duty = led.get(led_id, 0)
            if duty <= 0:
                setpoints[led_id] = 0.0
                continue
            period, actual = pwm_word(duty, self._period)
            channel.pulse(period, gap, settle, delay, hold)
            setpoints[led_id] = round(actual, 4)
            lit.append(channel)

        self._lit = lit
        self._settle_at = _ticks_add(now, gap_ms + settle_ms + delay_ms)
        self._done_at = _ticks_add(self._settle_at, on_ms)
        return setpoints

    def sustain(self, led: dict, ms: int) -> None:
        """
        Keeps LEDs on after the running capture, for a steady profile.

        The pulse is queued behind the capture's, which has taken its words
        by the time the capture is read, so the five words fit the joined
        FIFO and the pin goes over with a few PIO cycles low. Returns at
        once and leaves wait_done() bound to the capture. The state machine
        switches the LED off after ms on its own, so a loop that stops cannot
        leave it on; the next illuminate() or off() cuts it before that.

        :param led: Duty cycle setpoint per LED ID; missing IDs count as 0
        :param ms: Longest time the LEDs stay on
        :return: None
        :raises ValueError: If ms is negative
        """
        hold = phase_word(ms, self.pwm_hz)
        for led_id, channel in self._channels.items():
            duty = led.get(led_id, 0)
            if duty <= 0:
                continue
            period, _ = pwm_word(duty, self._period)
            # No gap, settle or delay; the IRQ fires at once and nothing
            # waits for it.
            channel.pulse(period, 0, 0, 0, hold)
            self._steady.append(channel)

    def wait_settled(self, timeout_ms: int) -> bool:
        """
        Blocks until every lit channel reports its IRQ.

        A dark capture has nothing to report, so it waits out its gap
        instead, which keeps the capture timing uniform.

        :param timeout_ms: Longest wait after the settle time
        :return: True once settled, False on timeout
        :rtype: bool
        """
        if self._settle_at is None:
            return True
        if not self._lit:
            while _ticks_diff(self._settle_at, _ticks_ms()) > 0:
                _sleep_ms(1)
            return True

        deadline = _ticks_add(self._settle_at, timeout_ms)
        while not all(channel.settled for channel in self._lit):
            if _ticks_diff(_ticks_ms(), deadline) > 0:
                return False
            _sleep_ms(1)
        return True

    def wait_done(self) -> None:
        """
        Blocks until the latest illumination has ended and the pins are low.

        :return: None
        """
        if self._done_at is None:
            return
        while _ticks_diff(self._done_at, _ticks_ms()) > 0:
            _sleep_ms(1)
        self._lit = []
        self._settle_at = None
        self._done_at = None

    def off(self) -> None:
        """
        Cuts every running pulse. For aborting a cycle, not for ending one.

        :return: None
        """
        for channel in self._channels.values():
            channel.off()
        self._lit = []
        self._steady = []
        self._settle_at = None
        self._done_at = None

    # =================================================================
    # Reporting and teardown
    # =================================================================

    def info(self) -> dict:
        """
        The leds, pio and pwm fields of the info record, as this driver runs.

        :return: Fragment for the info record, see describe()
        :rtype: dict
        """
        pins = {led_id: channel.pin_id for led_id, channel in self._channels.items()}
        return describe(self.pwm_hz, pins, self.pio_hz)

    def deinit(self) -> None:
        """
        Stops every channel and frees the program.

        :return: None
        """
        for channel in self._channels.values():
            channel.deinit()


def self_test(pulses: int = 3) -> None:
    """
    Pulses every LED in turn and reports whether the IRQ arrives.

    Not run on import. Call it explicitly, or run this module directly. The
    860 nm LED is invisible to the eye; a phone camera shows it as a faint
    violet. Every LED gets ungated pulses first, then gated ones, whose IRQ
    arrives after the pin has dropped.

    :param pulses: Pulses per LED and mode
    :return: None
    """
    leds = Leds()
    print(leds.info())
    try:
        for led_id in leds._channels:
            for gated in (False, True):
                for i in range(pulses):
                    if gated:
                        setpoints = leds.illuminate({led_id: 1.0}, 20, 200, 5, 0)
                    else:
                        setpoints = leds.illuminate({led_id: 1.0}, 20, 20, 0, 200)
                    settled = leds.wait_settled(50)
                    print(
                        f"{led_id} {'gated' if gated else 'lit'} pulse {i + 1}: "
                        f"{setpoints} settled={settled}"
                    )
                    leds.wait_done()
                    time.sleep(1)
    finally:
        leds.deinit()


if __name__ == "__main__":
    self_test()
