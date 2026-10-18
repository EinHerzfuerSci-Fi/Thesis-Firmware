"""
The hardware watchdog: started once, then fed from every wait.

machine.WDT cannot be stopped or changed once it runs, so it is started as
late as possible: after the boot, right before the loop, never on the way
there. Whatever blocks longer than the timeout after that resets the chip,
which shows as WDT_RESET in the next boot's info.

Modules that wait (the loop's idle, the supervisor's pause before a reset)
call feed() without knowing whether the watchdog runs; before start() and
with a timeout of 0 it does nothing.
"""

_wdt = None


def start(timeout_ms: int) -> bool:
    """
    Starts the watchdog, unless it runs already or is switched off.

    :param timeout_ms: Timeout in ms, 1000 to 8388 on the rp2 port; 0 leaves
        the watchdog off, for development, where an interrupted app would
        otherwise reset the board under the REPL
    :return: True if the watchdog runs after this call
    :rtype: bool
    """
    global _wdt
    if _wdt is None and timeout_ms > 0:
        from machine import WDT

        _wdt = WDT(timeout=timeout_ms)
    return _wdt is not None


def feed() -> None:
    """Restarts the countdown; a no-op while the watchdog is not running."""
    if _wdt is not None:
        _wdt.feed()


def running() -> bool:
    """Whether the watchdog has been started; it then runs until reset."""
    return _wdt is not None
