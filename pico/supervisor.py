"""
What main.py hands over to: starts app and catches whatever ends it.

Three jobs, each one that app cannot do for itself:

- Safe mode. For SAFE_MODE_WINDOW_MS after the start, a press on BOOTSEL
  keeps app from starting, so the REPL and mpremote get a board that runs
  nothing, and no watchdog. Pressed at power-up, BOOTSEL selects the ROM
  bootloader instead; the button counts only once MicroPython is up.
- Safe pins. The LED pins are driven low first thing, so after a soft reset
  or a boot that fails early nothing stays lit.
- Last resort. app reports and cleans up what fails in its own loop (err
  record, run end, card closed) and lets the exception go on; a failure
  while app boots never reaches app's handler at all. Both end here: the
  traceback goes to the console, and after FATAL_RESET_DELAY_S the board
  resets. The pause keeps a fault that hits every boot from turning into a
  reset loop that bumps the boot counter in flash every few seconds; the
  watchdog, if it already runs, is fed through it.
- Halt. One fault a reset cannot clear: a boot counter file that cannot be
  read (counters.FatalCounterError). Without a boot value no record can be
  built, and the broken file is still there after a reset, so the board
  stays in the REPL for reprovisioning instead of looping.

Ctrl-C is not a failure: KeyboardInterrupt goes up to the REPL. With the
watchdog running the board still resets within its timeout, see
config.WATCHDOG_MS for switching it off during development.

Its own constants are here, not in config: config is imported by app, and
a config that fails to import is one of the faults this has to survive.
"""

import sys
import time

import machine
import micropython
import rp2  # type: ignore[import-untyped]
import watchdog
from counters import FatalCounterError

# MicroPython-only; CPython's typeshed, which mypy reads for time, lacks them.
_ticks_ms = time.ticks_ms  # type: ignore[attr-defined]
_ticks_add = time.ticks_add  # type: ignore[attr-defined]
_ticks_diff = time.ticks_diff  # type: ignore[attr-defined]
_sleep_ms = time.sleep_ms  # type: ignore[attr-defined]

# How long BOOTSEL is watched after the start. Every boot waits this long.
SAFE_MODE_WINDOW_MS = 1000

# Pause between a fatal error and the reset. Long enough that a fault on
# every boot costs a few boots an hour rather than one every few seconds,
# and that Ctrl-C reaches the REPL before the board goes down.
FATAL_RESET_DELAY_S = 30

# Steps of every wait here: often enough for BOOTSEL to feel immediate and
# far below the watchdog's timeout.
_STEP_MS = 50

# A traceback raised in an interrupt handler (the capture's settle IRQ) is
# only printed if memory for it is set aside beforehand.
micropython.alloc_emergency_exception_buf(100)


def leds_off() -> None:
    """
    Drives every configured LED pin low, ignoring whatever fails.

    Runs before anything else and again on the way out, so it must not
    raise: without a config there are no pins to know, and the reset that
    follows leaves every pin an input with its pull-down anyway.

    :return: None
    """
    try:
        import config

        for pin_id in config.LED_PIN_ID.values():
            machine.Pin(pin_id, machine.Pin.OUT, value=0)
    except Exception:  # noqa: BLE001, S110 - best effort, see docstring
        pass


def safe_mode(window_ms: int = SAFE_MODE_WINDOW_MS) -> bool:
    """
    Watches BOOTSEL for a while after the start.

    :param window_ms: How long to watch, in ms
    :return: True if BOOTSEL was pressed within the window
    :rtype: bool
    """
    print("supervisor: hold BOOTSEL now for safe mode")
    deadline = _ticks_add(_ticks_ms(), window_ms)
    while _ticks_diff(deadline, _ticks_ms()) > 0:
        if rp2.bootsel_button():
            return True
        _sleep_ms(_STEP_MS)
    return False


def fatal(e: BaseException, delay_s: int = FATAL_RESET_DELAY_S) -> None:
    """
    Prints what ended app, waits, then resets the board.

    :param e: What app raised, or why it stopped otherwise
    :param delay_s: Pause before the reset, in s
    :return: None; returns only in the tests, where reset is a stub
    :raises KeyboardInterrupt: On Ctrl-C during the pause; the board stays
        in the REPL, until the watchdog resets it if it runs
    """
    print("supervisor: fatal, reset in {} s".format(delay_s))
    sys.print_exception(e)  # type: ignore[attr-defined]
    leds_off()
    deadline = _ticks_add(_ticks_ms(), delay_s * 1000)
    try:
        while _ticks_diff(deadline, _ticks_ms()) > 0:
            watchdog.feed()
            _sleep_ms(_STEP_MS)
    except KeyboardInterrupt:
        if watchdog.running():
            print("supervisor: watchdog runs, the board resets shortly")
        raise
    machine.reset()


def halt(e: BaseException) -> None:
    """
    Prints why the board cannot run and leaves it in the REPL, no reset.

    Only for faults a reset would meet again unchanged; the watchdog is not
    running yet when app's boot fails, so the board really stays up.

    :param e: What ended the boot
    :return: None
    """
    print("supervisor: halted, the board needs reprovisioning")
    sys.print_exception(e)  # type: ignore[attr-defined]
    leds_off()


def main() -> None:
    """
    Boots app and runs its loop, unless safe mode keeps it from starting.

    :return: None; returns only in safe mode
    """
    leds_off()
    if safe_mode():
        print("supervisor: safe mode, app not started")
        return
    try:
        import app

        app.run()
    except KeyboardInterrupt:
        leds_off()
        raise
    except FatalCounterError as e:
        halt(e)
        return
    except Exception as e:  # noqa: BLE001 - every other failure ends in a reset
        fatal(e)
        return
    # run() never returns; if it does, the board is not measuring either.
    fatal(RuntimeError("app.run returned"))
