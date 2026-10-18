"""
Gate driver for the illumination LEDs, timed by a PIO state machine.

A spectral capture needs the LED on for a known time before the TCS3448
starts integrating, and off again a known time after. Done from Python, both
edges drift by however long the WLAN driver or the garbage collector held the
interpreter, which on the Pico 2 W is milliseconds. A PIO state machine counts
the same intervals in hardware, so the edges land where the configuration
says and the capture record can state them as fact.

The program takes two words per pulse from the FIFO. The first carries the
pin level in bit 0 and the settle time in bits 1 to 31, the second the hold
time. Both count state machine cycles, which at the configured clock are
microseconds. After the settle time the state machine raises its IRQ, which
is the cue to start the integration; after the hold time it drops the pin.
A pulse with the pin level 0 is the dark frame, with the same timing.

Wiring: GPIO to a 150 Ohm resistor, resistor to the anode (long leg), cathode
to GND. The pad is switched to its 12 mA drive setting, the most a RP2350
GPIO delivers; a LED rated above that needs a transistor stage.
"""

import time

import rp2  # type: ignore[import-untyped]
from config import (
    LED_NIR_PIN_ID,
    LED_ON_MS,
    LED_PIO_HZ,
    LED_PIO_SM_ID,
    LED_SETTLE_MS,
)
from machine import Pin, mem32
from micropython import const

# MicroPython-only; CPython's typeshed, which mypy reads for time, lacks them.
_ticks_ms = time.ticks_ms  # type: ignore[attr-defined]
_ticks_diff = time.ticks_diff  # type: ignore[attr-defined]
_sleep_ms = time.sleep_ms  # type: ignore[attr-defined]

# Reported in the info record as pio.prog. Bump it whenever the program or
# the layout of its FIFO words changes.
PROG = "led_gate/1"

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

# Bits the settle time has in the first FIFO word, next to the pin level.
_SETTLE_BITS = const(31)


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


@rp2.asm_pio(out_init=rp2.PIO.OUT_LOW, out_shiftdir=rp2.PIO.SHIFT_RIGHT)
def _led_gate():
    pull(block)  # word 1: bit 0 pin level, bits 1..31 settle cycles
    out(pins, 1)
    out(x, 31)
    label("settle")
    jmp(x_dec, "settle")  # one cycle per iteration
    irq(rel(0))  # settled: the CPU may start the integration
    pull(block)  # word 2: hold cycles
    out(x, 32)
    label("hold")
    jmp(x_dec, "hold")
    mov(pins, null)  # off; wraps back to the next pull


class LedGate:
    """
    One LED on one PIO state machine.

    :ivar pin_id: GPIO number the LED is wired to
    :type pin_id: int
    :ivar hz: State machine clock in Hz
    :type hz: int
    :ivar settled: True once the latest pulse has passed its settle time
    :type settled: bool
    :ivar pulses: Pulses queued since construction
    :type pulses: int
    """

    def __init__(
        self,
        pin_id: int = LED_NIR_PIN_ID,
        sm_id: int = LED_PIO_SM_ID,
        hz: int = LED_PIO_HZ,
    ) -> None:
        """
        Claims the pin and the state machine and loads the gate program.

        :param pin_id: GPIO number the LED is wired to
        :param sm_id: State machine id, 0 to 11 on the RP2350
        :param hz: State machine clock; a multiple of 1000 so that
            milliseconds convert to whole cycles
        :return: None
        :raises ValueError: If hz is not a multiple of 1000
        """
        if hz % 1000:
            raise ValueError("hz must be a multiple of 1000")

        Pin(pin_id, Pin.OUT, value=0)
        set_drive_12ma(pin_id)

        self.pin_id = pin_id
        self.hz = hz
        self.settled = False
        self.pulses = 0
        self._cycles_per_ms = hz // 1000
        self._sm_id = sm_id
        self._sm = rp2.StateMachine(sm_id, _led_gate, freq=hz, out_base=Pin(pin_id))
        self._sm.irq(self._on_settled)
        self._sm.active(1)

    def _on_settled(self, _sm) -> None:
        """
        Runs as a soft IRQ when the state machine reports the settle time.

        Only sets the flag; the I2C work that follows belongs in the main
        loop, not in an interrupt.

        :param _sm: The state machine, passed by MicroPython and unused
        :return: None
        """
        self.settled = True

    # =================================================================
    # Pulses
    # =================================================================

    def pulse(
        self,
        settle_ms: int = LED_SETTLE_MS,
        on_ms: int = LED_ON_MS,
        on: bool = True,
    ) -> None:
        """
        Queues one pulse: settle, IRQ, hold, off.

        Returns at once; the state machine does the waiting. The FIFO holds
        four words, so two pulses can be queued ahead, but ``settled`` only
        tracks the latest one. Wait for it before queueing the next.

        :param settle_ms: Time the LED is on before the IRQ fires
        :param on_ms: Time the LED stays on after the IRQ
        :param on: False queues a dark frame with the same timing
        :return: None
        :raises ValueError: If a time does not fit its FIFO field
        """
        settle = settle_ms * self._cycles_per_ms
        hold = on_ms * self._cycles_per_ms
        if settle < 0 or settle >> _SETTLE_BITS:
            raise ValueError("settle time out of range")
        if hold < 0 or hold >> 32:
            raise ValueError("on time out of range")

        self.settled = False
        self._sm.put((settle << 1) | (1 if on else 0))
        self._sm.put(hold)
        self.pulses += 1

    def wait_settled(self, timeout_ms: int) -> bool:
        """
        Blocks until the latest pulse reports its settle time.

        :param timeout_ms: Longest wait; the settle time plus a margin
        :return: True if the IRQ came, False on timeout
        :rtype: bool
        """
        start = _ticks_ms()
        while not self.settled:
            if _ticks_diff(_ticks_ms(), start) > timeout_ms:
                return False
            _sleep_ms(1)
        return True

    # =================================================================
    # Teardown
    # =================================================================

    def deinit(self) -> None:
        """
        Stops the state machine and frees its instruction memory.

        Needed when the driver is created again without a reset in between,
        as a script rerun from the editor does: every load copies the program
        into the PIO's 32 instruction memory, and the third copy fails with
        ENOMEM.

        :return: None
        """
        self._sm.active(0)
        self._sm.irq(None)
        try:
            rp2.PIO(self._sm_id // _SM_PER_PIO).remove_program(_led_gate)
        except ValueError:
            pass  # already removed


def self_test(pin_id: int = LED_NIR_PIN_ID, pulses: int = 5) -> None:
    """
    Pulses the LED a few times and reports whether the settle IRQ arrives.

    Not run on import. Call it explicitly, or run this module directly. The
    860 nm LED is invisible to the eye; a phone camera shows it as a faint
    violet, and 1.5 V across the 150 Ohm resistor means 10 mA are flowing.

    :param pin_id: GPIO number the LED is wired to
    :param pulses: How many pulses to run
    :return: None
    """
    led = LedGate(pin_id)
    print(f"LED gate on GP{pin_id}, program {PROG} at {led.hz} Hz")
    try:
        for i in range(pulses):
            led.pulse()
            settled = led.wait_settled(LED_SETTLE_MS + 50)
            print(f"pulse {i + 1}: settled={settled}")
            _sleep_ms(LED_ON_MS)
            time.sleep(1)
    finally:
        led.deinit()


if __name__ == "__main__":
    self_test()
