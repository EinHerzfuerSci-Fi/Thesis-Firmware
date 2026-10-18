"""
The boot and run counters, kept on flash so they survive a reboot.

Both header fields have to stay unique per device: (dev, boot) for every
record outside data, (dev, run) for a run. FlashCounter.next therefore
increments the stored value and writes it before handing it out. A power
loss between the write and the first record skips a value, but never hands
the same one out twice.

A value is written to <path>.tmp and renamed over <path>. rename on LittleFS
is atomic, so after a power loss there is either the old or the new file,
never an empty one.

FlashCounter builds no records: dev, fw and seq are not known here, and the
boot counter is read before any record can exist. A value that cannot be
secured raises CounterError, and the caller decides what to do: a run is
refused, a boot reports an err record once records can be built.

The one critical case: a counter created with critical=True (the boot
counter) that has no value at all, because its file cannot be read. Without
boot no header can be built, so the firmware cannot write a single record.
That raises FatalCounterError, and the caller must stop instead of carrying
on. A reset does not help: the broken file is still there after it, and the
device would loop. It needs reprovisioning.
"""

import os

from micropython import const

_ENOENT: int = const(2)
_EINVAL: int = const(22)

# err.module for everything this file reports.
MODULE: str = "counters"


def _code(e) -> int:
    """err.code for an OSError: its errno, or -1 if it has none."""
    if e.args and isinstance(e.args[0], int):
        return e.args[0]
    return -1


class CounterError(Exception):
    """
    A counter value could not be secured on flash.

    Carries the err.reason and err.code for the err record the caller
    builds, and the value that would have been handed out, if one is known.
    Using that value risks a duplicate (dev, boot) or (dev, run): it was
    not stored, so the next boot hands it out again.
    """

    def __init__(self, reason: str, code: int, value: int | None = None) -> None:
        """
        Creates the error.

        :param reason: err.reason, human-readable
        :param code: err.code, an errno where there is one
        :param value: The unsecured value, or None if no value is known
        """
        super().__init__(reason, code)
        self.reason: str = reason
        self.code: int = code
        self.value: int | None = value


class FatalCounterError(CounterError):
    """
    A critical counter has no value at all; the firmware cannot run.

    Raised only for a counter created with critical=True whose file cannot
    be read. value is always None. The caller stops, it does not reset.
    """


class FlashCounter:
    """A counter on flash that never hands out a value twice."""

    def __init__(self, path: str, critical: bool = False) -> None:
        """
        Creates the counter; nothing is read until next().

        :param path: File holding the last value handed out
        :param critical: The firmware cannot run without a value; a read
            failure raises FatalCounterError. True for the boot counter.
        """
        self._path: str = path
        self._tmp: str = path + ".tmp"
        self._critical: bool = critical

    def next(self) -> int:
        """
        Increments the stored value, writes it, and only then returns it.

        A missing file is a new device and starts at 0. A file that cannot
        be read is never treated as missing: counting from 0 again would
        repeat values. It is left untouched as evidence.

        :return: The new value, already on flash
        :rtype: int
        :raises FatalCounterError: A critical counter could not be read
        :raises CounterError: The value could not be read or written
        """
        try:
            last = self._read_last()
        except CounterError as e:
            if self._critical:
                raise FatalCounterError(e.reason, e.code) from e
            raise
        value = 0 if last is None else last + 1
        self._write(value)
        return value

    def _read_last(self) -> int | None:
        """
        The last value handed out, or None on a new device.

        Order of trust: the file itself, then <path>.tmp. A valid file wins
        over a valid tmp, because a tmp left behind by a power loss before
        the rename was never handed out. tmp alone is used only when the
        file is missing or broken.

        :return: The last value, or None if none was ever stored
        :rtype: int | None
        :raises CounterError: The file is broken and tmp does not help
        """
        try:
            return self._parse(self._path)
        except OSError as e:
            if _code(e) != _ENOENT:
                raise CounterError("read failed", _code(e)) from e
            missing = True
        except ValueError:
            missing = False

        try:
            return self._parse(self._tmp)
        except (OSError, ValueError):
            pass

        if missing:
            # Neither file holds a value. A tmp that is missing or broken
            # here is a first write that never reached the rename, so no
            # value was handed out yet.
            return None
        raise CounterError("counter file corrupt", _EINVAL)

    @staticmethod
    def _parse(path: str) -> int:
        """
        Reads one counter file.

        :param path: File to read
        :return: The value it holds
        :rtype: int
        :raises OSError: The file cannot be opened or read
        :raises ValueError: It does not hold one non-negative decimal number
        """
        with open(path) as f:
            text: str = f.read().strip()
        if not text.isdigit():
            raise ValueError(text)
        return int(text)

    def _write(self, value: int) -> None:
        """
        Stores value atomically: write tmp, then rename it over the file.

        :param value: The value to store
        :return: None
        :raises CounterError: The value did not reach flash
        """
        try:
            with open(self._tmp, "w") as f:
                f.write("{}\n".format(value))
            os.rename(self._tmp, self._path)
        except OSError as e:
            raise CounterError("write failed", _code(e), value) from e
