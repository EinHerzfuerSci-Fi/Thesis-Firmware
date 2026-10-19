"""Host tests for supervisor.py and watchdog.py: safe mode, last resort, feeding."""

import sys
import types

import machine
import pytest
import rp2
import supervisor
import watchdog


class FakeWDT:
    """machine.WDT that counts its feeds."""

    created: list = []

    def __init__(self, timeout):
        self.timeout = timeout
        self.feeds = 0
        FakeWDT.created.append(self)

    def feed(self):
        self.feeds += 1


@pytest.fixture(autouse=True)
def board(monkeypatch):
    """A board without watchdog, BOOTSEL released, reset and traceback recorded."""
    FakeWDT.created = []
    resets = []
    printed = []
    monkeypatch.setattr(watchdog, "_wdt", None)
    monkeypatch.setattr(machine, "WDT", FakeWDT)
    monkeypatch.setattr(machine, "reset", lambda: resets.append(True))
    monkeypatch.setattr(rp2, "bootsel_button", lambda: 0)
    monkeypatch.setattr(sys, "print_exception", printed.append, raising=False)
    return types.SimpleNamespace(resets=resets, printed=printed)


def _app(monkeypatch, run):
    """Installs a stand-in for app whose run() is the given function."""
    monkeypatch.setitem(sys.modules, "app", types.SimpleNamespace(run=run))


# watchdog.py


def test_watchdog_feed_is_a_no_op_before_start():
    watchdog.feed()
    assert not watchdog.running()
    assert FakeWDT.created == []


def test_watchdog_timeout_zero_leaves_it_off():
    assert watchdog.start(0) is False
    assert not watchdog.running()


def test_watchdog_starts_once_and_feeds():
    assert watchdog.start(8000) is True
    assert watchdog.start(1000) is True
    assert len(FakeWDT.created) == 1
    assert FakeWDT.created[0].timeout == 8000
    watchdog.feed()
    assert FakeWDT.created[0].feeds == 1


# supervisor.py


def test_bootsel_in_window_keeps_app_from_starting(monkeypatch, board, ticks):
    started = []
    _app(monkeypatch, lambda: started.append(True))
    monkeypatch.setattr(rp2, "bootsel_button", lambda: 1 if ticks.now >= 500 else 0)
    supervisor.main()
    assert started == []
    assert board.resets == []


def test_bootsel_after_window_is_ignored(monkeypatch, ticks):
    pressed_from = supervisor.SAFE_MODE_WINDOW_MS + 100

    def button():
        return 1 if ticks.now >= pressed_from else 0

    monkeypatch.setattr(rp2, "bootsel_button", button)
    assert supervisor.safe_mode() is False


def test_failing_app_resets_after_the_pause(monkeypatch, board, ticks):
    error = OSError(5, "EIO")

    def run():
        raise error

    _app(monkeypatch, run)
    supervisor.main()
    assert board.printed == [error]
    assert board.resets == [True]
    pause_ms = supervisor.FATAL_RESET_DELAY_S * 1000
    assert ticks.now >= supervisor.SAFE_MODE_WINDOW_MS + pause_ms


def test_pause_feeds_a_running_watchdog(monkeypatch, board):
    watchdog.start(8000)
    wdt = FakeWDT.created[0]
    supervisor.fatal(RuntimeError("boom"), delay_s=10)
    # One feed per step, so no gap comes close to the timeout.
    assert wdt.feeds >= 10_000 // supervisor._STEP_MS
    assert board.resets == [True]


def test_app_run_returning_is_fatal(monkeypatch, board):
    _app(monkeypatch, lambda: None)
    supervisor.main()
    assert isinstance(board.printed[0], RuntimeError)
    assert board.resets == [True]


def test_ctrl_c_goes_to_the_repl(monkeypatch, board):
    def run():
        raise KeyboardInterrupt

    _app(monkeypatch, run)
    with pytest.raises(KeyboardInterrupt):
        supervisor.main()
    assert board.resets == []


def test_ctrl_c_during_the_pause_skips_the_reset(monkeypatch, board):
    def interrupted(ms):
        raise KeyboardInterrupt

    monkeypatch.setattr(supervisor, "_sleep_ms", interrupted)
    with pytest.raises(KeyboardInterrupt):
        supervisor.fatal(RuntimeError("boom"))
    assert board.resets == []


def test_leds_off_drives_every_led_pin_low(monkeypatch):
    driven = []

    class Pin:
        OUT = 1

        def __init__(self, pin_id, mode, value):
            driven.append((pin_id, mode, value))

    monkeypatch.setattr(machine, "Pin", Pin)
    import config

    supervisor.leds_off()
    assert sorted(driven) == sorted((p, 1, 0) for p in config.LED_PIN_ID.values())


def test_leds_off_survives_a_failing_pin(monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError("invalid pin")

    monkeypatch.setattr(machine, "Pin", broken)
    supervisor.leds_off()


def test_unreadable_boot_counter_halts_without_reset(monkeypatch, board):
    from counters import FatalCounterError

    def run():
        raise FatalCounterError("read failed", 5)

    _app(monkeypatch, run)
    supervisor.main()
    assert isinstance(board.printed[0], FatalCounterError)
    assert board.resets == []
