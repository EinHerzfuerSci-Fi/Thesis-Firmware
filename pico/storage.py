"""
Durable copy of every Pico record on the microSD card, as JSON Lines.

Storage receives finished records, header included, serialises each once and
appends it to the current log file under LOG_DIR. While the card is missing
or failing it keeps the lines in a bounded RAM buffer and replays them in
order once a mount succeeds. It never builds a record: errors leave through
the on_error callback, and the tele.sd, tele.buf and info.sd groups are
returned for the record builder to place.

Three states, named as in the Datenspec: DISCONNECTED (not mounted),
CONNECTED (writing to the card) and DEGRADED (the card failed; buffering
until a mount succeeds).
"""

import json
import os
import time

import sd_driver
from config import (
    LOG_BUFFER_BYTES,
    LOG_BUFFER_RECORDS,
    LOG_DIR,
    LOG_ROTATE_BYTES,
    SD_MOUNT_POINT,
    flush_policy,
)
from datenspec_const import STATE_CONNECTED, STATE_DEGRADED, STATE_DISCONNECTED
from micropython import const

# MicroPython has no typing module. mypy treats any name TYPE_CHECKING as
# true, so the import only ever happens for the type checker.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import TextIO

# MicroPython-only; CPython's typeshed, which mypy reads for time, lacks them.
_ticks_ms = time.ticks_ms  # type: ignore[attr-defined]
_ticks_diff = time.ticks_diff  # type: ignore[attr-defined]

_EBADF: int = const(9)
_EEXIST: int = const(17)
_ENOMEM: int = const(12)
_EINVAL: int = const(22)

# err.module for everything this file reports.
MODULE: str = "storage"

# =====================================================================
# Serialisation
# =====================================================================

# One line per record, compact like the Datenspec examples: the default
# ", " and ": " separators cost two bytes per field on the card and in RAM.
# MicroPython only accepts separators from 1.20 on, so probe once at import.
try:
    json.dumps({}, separators=(",", ":"))
except TypeError:

    def _dumps(record: dict) -> str:
        return json.dumps(record)

else:

    def _dumps(record: dict) -> str:
        return json.dumps(record, separators=(",", ":"))


# =====================================================================
# States
# =====================================================================

# Internal states are small ints for cheap comparisons. The names are the
# Datenspec enum for tele.sd.state and err.state, so state_name is the wire
# value and never needs translating.

DISCONNECTED: int = const(0)
CONNECTED: int = const(1)
DEGRADED: int = const(2)

_STATE_NAMES = {
    DISCONNECTED: STATE_DISCONNECTED,
    CONNECTED: STATE_CONNECTED,
    DEGRADED: STATE_DEGRADED,
}

# =====================================================================
# Error reporting
# =====================================================================


def print_error(module: str, reason: str, code: int, state: str | None) -> None:
    """
    Default on_error: prints the error and stores nothing.

    Storage cannot build an err record itself, it has no dev, fw, boot or
    seq. Until a record builder is passed as on_error, errors only reach the
    console.

    :param module: err.module, always "storage" from this file
    :param reason: err.reason
    :param code: err.code, an errno where there is one
    :param state: err.state, the wire name of the state at the time
    :return: None
    """
    print("err {} {} {} {}".format(module, reason, code, state))

# =====================================================================
# Storage Class
# =====================================================================


class Storage:
    """
    The record log on the SD card, with a RAM buffer for when it is missing.

    Usage: mount() once at boot, write_record() for every finished record
    and publish the line it returns, set uplink_status once per cycle, and
    call mount() again while DEGRADED to bring the card back. Reads for tele
    and info go through tele_sd(), tele_buf() and info_sd().

    Nothing here raises on a card failure. Every failure degrades, reports
    through on_error and is retried by the next mount().
    """

    def __init__(
        self,
        driver=sd_driver,
        mount_point: str = SD_MOUNT_POINT,
        on_Event: bool = True,
        buffer_cap: int = LOG_BUFFER_RECORDS,
        buffer_bytes: int = LOG_BUFFER_BYTES,
        on_error=print_error,
    ):
        """
        Sets up an unmounted Storage; nothing touches the card until mount.

        :param driver: The card layer, sd_driver or a stand-in with the same
            mount(mount_point) and unmount(mount_point) functions
        :param mount_point: Where the card's filesystem is mounted
        :param on_Event: Unused, kept so existing calls do not break
        :param buffer_cap: RAM buffer bound in records; tele.buf.cap
        :param buffer_bytes: RAM buffer bound in bytes, the one that
            protects the heap
        :param on_error: Called as on_error(module, reason, code, state) for
            every error Storage hits. The receiver builds the complete err
            record, header included, and hands it back through
            write_record(record, flush=True) and to the uplink. See
            _report_error for the rules it can rely on.
        """
        self._driver = driver
        self._mount_point: str = mount_point
        self._on_Event: bool = on_Event
        self._buffer_cap: int = buffer_cap
        self._buffer_max_bytes: int = buffer_bytes
        self._on_error = on_error
        self._reporting: bool = False
        self._errors_suppressed: int = 0

        self.uplink_status = False
        """Whether records reach the broker; picks the flush policy. Set by
        the main loop from the MQTT client once per cycle."""

        self._state: int = DISCONNECTED
        self._card = None
        self._log_file: TextIO | None = None
        """The open log file while CONNECTED, else None; read it via _file()."""
        self._log_path: str | None = None
        """Path of the open log file while CONNECTED, else None."""
        self._log_bytes: int = 0
        """Size of the open log file, counted as lines go in."""

        self._buffer: list = []
        """Serialised lines not yet on the card, oldest first, any kind."""
        self._buffer_bytes: int = 0
        """Sum of the line lengths in _buffer, kept in step with it."""
        self._dropped: int = 0
        """Lines discarded from a full buffer since this object was created."""
        self._dropped_since_drain: int = 0
        """Lines discarded in the current outage, reported by the next drain."""

        self._records_since_last_flush: int = 0
        self._last_flush_ms: int = _ticks_ms()
        self._last_err: str | None = None

    # Class Lifecycle functions
    def __enter__(self):
        """Mounts; a failed mount still enters, in DEGRADED."""
        self.mount()
        return self

    def __exit__(self, exc_type, exc, tb):
        """Unmounts, whatever happened inside the block."""
        self.unmount()
        return False  # to never suppress exceptions here

    # Class reports
    def __repr__(self) -> str:
        """Shows the state and the mount point, e.g. <Storage CONNECTED ...>."""
        return "<Storage {} mount_point={}>".format(
            _STATE_NAMES[self._state], self._mount_point
        )

    # Helper functions
    @staticmethod
    def _ensure_log_dir():
        try:
            os.mkdir(LOG_DIR)
        except OSError as e:
            if e.args[0] != _EEXIST:
                raise

    @staticmethod
    def _path_after(path: str) -> str:
        """The log file that follows path: 00041.jsonl -> 00042.jsonl."""
        name = path.rsplit("/", 1)[-1]
        return LOG_DIR + "/{:05d}.jsonl".format(int(name[:5]) + 1)

    @staticmethod
    def _next_log_path() -> str:
        names = sorted(n for n in os.listdir(LOG_DIR) if n.endswith(".jsonl"))
        if names:
            newest = LOG_DIR + "/" + names[-1]
            if os.stat(newest)[6] < LOG_ROTATE_BYTES:
                return newest
            return Storage._path_after(newest)
        return LOG_DIR + "/00000.jsonl"

    @staticmethod
    def _tail(path: str) -> tuple:
        """
        Size of the log file and whether its last line is unfinished.

        A power cut during a write can leave the last line without its
        newline. Appending to it would glue the next record onto the broken
        one and make both unreadable, so mount checks this first.

        :param path: The log file about to be opened for appending
        :return: (size in bytes, True if the file ends mid-line); (0, False)
            for a missing or empty file
        :rtype: tuple
        """
        try:
            size: int = os.stat(path)[6]
        except OSError:
            return 0, False  # not created yet
        if size == 0:
            return 0, False
        with open(path, "rb") as f:
            f.seek(size - 1)
            return size, f.read(1) != b"\n"

    def _report_error(self, reason: str, error_code: int) -> None:
        """
        Hands one error to on_error, the only way errors leave Storage.

        Rules the receiver can rely on:

        - Only the first of a run of identical errors is passed on, so a
          card that fails the same way on every write costs one err record,
          not one per record. A mount or unmount starts a new run.
        - The receiver may call write_record from inside the callback.
          Storage is always in a consistent state when it calls out.
        - An error raised while the receiver is writing its err record is
          not reported again: no err record about an err record, and no
          recursion. It is counted in errors_suppressed instead.
        - An exception from the receiver is printed and swallowed. A bug in
          error reporting must not stop the logging it reports on.

        :param reason: err.reason, human-readable
        :param error_code: err.code, an errno where there is one
        :return: None
        """
        error_key = "{}:{}".format(reason, error_code)
        if self._last_err == error_key:
            return
        self._last_err = error_key

        if self._reporting:
            self._errors_suppressed += 1
            return

        self._reporting = True
        try:
            self._on_error(MODULE, reason, error_code, self.state_name)
        except Exception as e:  # noqa: BLE001
            print("storage: on_error failed:", repr(e))
        finally:
            self._reporting = False

    def _buffer_line(self, line: str) -> None:
        """
        Appends one line to the RAM buffer, dropping the oldest when full.

        Bounded twice: by records, because that is what tele.buf reports,
        and by bytes, because that is what runs out. A data record with all
        its captures is over a kilobyte, so the record bound alone would
        allow more than the heap holds.

        Drops are only counted here. Reporting them as a buffered line would
        not work: in a long outage that line is the oldest one and gets
        dropped itself. The next drain reports the count instead.

        :param line: A serialised record without newline
        :return: None
        """
        self._buffer.append(line)
        self._buffer_bytes += len(line)

        # The newest line always stays, even if it alone exceeds the bound.
        while len(self._buffer) > 1 and (
            len(self._buffer) > self._buffer_cap
            or self._buffer_bytes > self._buffer_max_bytes
        ):
            self._buffer_bytes -= len(self._buffer.pop(0))
            self._dropped += 1
            self._dropped_since_drain += 1

    def _degrade(self, reason: str, error_code: int) -> None:
        """
        Single point of changing the state to DEGRADED in this class.

        Releases the card every time, not only on the way into DEGRADED: a
        mount attempt from DEGRADED can get as far as mounting the card and
        then fail to open the log. Left mounted, that card would make every
        later vfs.mount on the same point fail, and Storage would stay
        DEGRADED until a reboot. Unmounting nothing is a cheap no-op.

        :param reason: why the degradation happened
        :param error_code: what error code was returned
        :return: None
        """
        self._state = DEGRADED

        if self._log_file is not None:
            try:
                self._log_file.close()
            except OSError:
                # Nothing left to do about it: the card is being given up.
                pass

        self._driver.unmount(self._mount_point)
        self._log_file = None
        self._log_path = None
        self._card = None

        self._report_error(reason, error_code)

    def _flush_if_due(self) -> bool:
        """Flushes the log file if it is due to be flushed.

        Either because of the amount of records or time since the last flush.

        The time bound runs on ticks_ms, never on time.time(): the wall clock
        jumps from the 2000 epoch to the real date at the first NTP sync, and
        again at every correction, which would fire the bound at once or
        never. Ticks wrap after about 12.4 days, so they are only ever
        compared through ticks_diff. That stays correct for differences up
        to half the period; a write after more than about 6.2 days of
        silence may see a wrong sign, which only defers the flush to the
        record bound.

        :return: True if the log file was flushed, False otherwise.
        :rtype: bool
        """
        records, seconds = flush_policy(self.uplink_status)
        elapsed_ms: int = _ticks_diff(_ticks_ms(), self._last_flush_ms)
        if self._records_since_last_flush >= records or elapsed_ms >= seconds * 1000:
            self._flush()
            return True

        return False

    def _file(self) -> TextIO:
        """
        The open log file, for every write, flush and close.

        Raises OSError(EBADF) rather than letting None through: every caller
        already turns an OSError into a degrade, while an AttributeError on
        None would escape all of them.

        :return: The open log file
        :rtype: TextIO
        :raises OSError: EBADF if no log file is open
        """
        if self._log_file is None:
            raise OSError(_EBADF, "no open log file")
        return self._log_file

    def _flush(self) -> None:
        """Pushes the log file to the card and restarts both flush bounds."""
        self._file().flush()
        self._records_since_last_flush = 0
        self._last_flush_ms = _ticks_ms()

    def _rotate_if_needed(self) -> bool:
        """
        Moves on to the next log file once the current one reaches its size.

        The old file is flushed and closed before the new one is opened, so
        a failure in between loses nothing that was written. Records are
        never split across files; a file ends up at most one line over the
        limit.

        :return: True if a new file was started
        :rtype: bool
        :raises OSError: From flush, close or open; the caller degrades
        """
        if self._log_bytes < LOG_ROTATE_BYTES:
            return False

        self._flush()
        self._file().close()
        self._log_file = None
        if self._log_path is None:
            raise OSError(_EBADF, "no log path to rotate from")
        self._log_path = self._path_after(self._log_path)
        self._log_file = open(self._log_path, "a")
        self._log_bytes = 0
        return True

    def _write_line(self, line: str) -> None:
        # One write call per record: a power cut then leaves at most one
        # partial line, never a complete line without its newline.
        self._file().write(line + "\n")
        self._log_bytes += len(line) + 1

    def _drain_buffers(self) -> bool:
        """
        Replays the RAM buffer into the log file in arrival order and clears it.

        If lines were dropped during the outage, the drop count is reported
        first, while the card is known to be there: the receiver's err
        record then goes straight to the card, right before the oldest
        surviving line, and cannot be dropped in turn.

        If the card fails halfway, the whole buffer is kept and replayed
        again on the next mount. The lines that did land are then on the
        card twice, which the pipeline resolves by (dev, boot, k, seq).

        The drop count restarts as soon as it is reported, whether or not
        the report reached the card: a report that ended up in the buffer
        is replayed with the rest. Each report then counts its own drops,
        and the reports on the card add up to dropped.

        :return: True if the buffer reached the card, False on degradation
        :rtype: bool
        """
        if self._state != CONNECTED:
            return False

        if not self._buffer and not self._dropped_since_drain:
            return True

        if self._dropped_since_drain:
            reason = "buffer_overflow: {} lines dropped".format(
                self._dropped_since_drain
            )
            self._dropped_since_drain = 0
            self._report_error(reason, _ENOMEM)
            # Writing that report may itself have taken the card away.
            if self._state != CONNECTED:
                return False

        try:
            for line in self._buffer:
                self._write_line(line)
                # A full buffer is larger than one log file.
                self._rotate_if_needed()
            self._flush()
        except OSError as e:
            self._degrade("drain", e.args[0] if e.args else 0)
            return False

        self._buffer = []
        self._buffer_bytes = 0
        return True

    def _write(self, line: str, flush: bool) -> bool:
        """
        Core write logic: puts one line on the card, or into the RAM buffer.

        :param line: The serialised record, without the trailing newline
        :param flush: Flush right after the write instead of by policy
        :return: True if the line reached the card
        :rtype: bool
        """
        pe: str = "write"  # possible error
        if self._state == CONNECTED:
            try:
                self._write_line(line)
                self._records_since_last_flush += 1
                pe = "flush"
                if flush:
                    self._flush()
                else:
                    self._flush_if_due()
                pe = "rotate"
                self._rotate_if_needed()
            except OSError as e:
                self._degrade(pe, e.args[0] if e.args else 0)

        # not an else statement to catch possible degradation above
        if self._state != CONNECTED:
            self._buffer_line(line)
            return False

        return True

    # Public write path

    def write_record(self, record: dict, flush: bool = False) -> str | None:
        """
        Stores one finished record and returns the line it was stored as.

        The record arrives complete, header included, and is not changed
        here. It is serialised exactly once, before anything touches the
        file, so a value json cannot encode never leaves half a line on the
        card. The returned line is what the caller publishes, which is what
        makes the stream and the card carry the same bytes.

        A NaN or infinite float does not raise in json.dumps; MicroPython
        writes it as a bare nan or inf, which is not valid JSON. The record
        builder has to replace those with None before the record gets here.

        :param record: The complete record, as built by the record builder
        :param flush: Flush immediately. For run, info and err records,
            whose loss would damage the evaluation; everything else follows
            the flush policy.
        :return: The serialised line without newline, or None if the record
            could not be serialised and was dropped
        :rtype: str | None
        """
        try:
            line: str = _dumps(record)
        except (TypeError, ValueError):
            self._report_error("serialise", _EINVAL)
            return None

        self._write(line, flush)
        return line

    # State
    @property
    def state(self) -> int:
        """
        The internal state, one of DISCONNECTED, CONNECTED or DEGRADED.

        :return: state
        :rtype: int
        """
        return self._state

    @property
    def state_name(self) -> str:
        """
        The state as its Datenspec wire value, for tele.sd and err.state.

        :return: state_name
        :rtype: str
        """
        return _STATE_NAMES[self._state]

    # Buffer, for tele.buf

    @property
    def buffer_fill(self) -> int:
        """
        Records currently waiting in RAM for the card; tele.buf.fill.

        Never above buffer_cap: the bound is enforced on every append.
        """
        return len(self._buffer)

    @property
    def buffer_cap(self) -> int:
        """
        Buffer capacity in records; tele.buf.cap.

        The byte bound can make the buffer drop lines before fill reaches
        this, when the records are large.
        """
        return self._buffer_cap

    @property
    def dropped(self) -> int:
        """Lines discarded from a full buffer since boot."""
        return self._dropped

    @property
    def errors_suppressed(self) -> int:
        """Errors not reported because they happened inside on_error."""
        return self._errors_suppressed

    # Card capacity, for info.sd

    def capacity(self) -> tuple | None:
        """
        Size and free space of the card in bytes, or None without a card.

        Asks the filesystem, so it costs a FAT read; meant for info once per
        boot, not for every cycle. The values exceed MicroPython's small int
        range on any real card and come back as long ints, which json
        writes like any other integer.

        A card that fails to answer here is gone as surely as one that fails
        a write, so this degrades the same way.

        :return: (total, free) with free <= total, or None unless CONNECTED
        :rtype: tuple | None
        """
        if self._state != CONNECTED:
            return None

        try:
            stat = os.statvfs(self._mount_point)
        except OSError as e:
            self._degrade("statvfs", e.args[0] if e.args else 0)
            return None

        # f_frsize is the fragment size the block counts are in; on FAT it
        # equals the cluster size, as does f_bsize.
        total: int = stat[1] * stat[2]
        free: int = stat[1] * stat[3]
        return total, min(free, total)

    # Spec groups, ready to place into tele and info records

    def tele_sd(self) -> dict:
        """The tele.sd group. Never None: the state is the information."""
        return {"state": self.state_name}

    def tele_buf(self) -> dict:
        """The tele.buf group; fill <= cap always holds."""
        return {"fill": self.buffer_fill, "cap": self.buffer_cap}

    def info_sd(self) -> dict | None:
        """The info.sd group, or None if no card is mounted."""
        cap = self.capacity()
        if cap is None:
            return None
        return {"total": cap[0], "free": cap[1]}

    # SD Card Lifecycle functions

    def mount(self) -> bool:
        """
        Mounts the card, opens the log and replays the RAM buffer.

        Opens the newest log file if it is below LOG_ROTATE_BYTES, else the
        next one, and ends an unfinished last line first. On success the
        state is CONNECTED and the buffer is on the card; on any failure it
        is DEGRADED and the card is released again. Safe to call repeatedly
        while DEGRADED, which is how the card comes back.

        :return: True if CONNECTED afterwards, also if it already was
        :rtype: bool
        """
        if self._state == CONNECTED:
            return True

        try:
            self._card = self._driver.mount(self._mount_point)
        except OSError as e:
            self._degrade("mounting", e.args[0] if e.args else 0)
            return False
        pe = "path_assigning"
        try:
            self._ensure_log_dir()
            self._log_path = self._next_log_path()
            pe = "read_tail"
            self._log_bytes, unfinished = self._tail(self._log_path)
            pe = "open_file"
            self._log_file = open(self._log_path, "a")
            if unfinished:
                # Ends the broken line so the next record starts clean. The
                # broken line stays: it is evidence, and readers skip it.
                pe = "repair_tail"
                self._write_line("")
        except OSError as e:
            self._degrade(pe, e.args[0] if e.args else 0)
            return False

        self._state = CONNECTED
        # Reset of last error as we are in a good state again and
        # to allow the same error to be reported again.
        self._last_err = None
        if unfinished:
            # Not an errno: the code is 0. Reported once the card is usable,
            # so the receiver's err record lands right after the repair.
            self._report_error("repaired unfinished last line", 0)
        self._drain_buffers()
        return True

    def unmount(self) -> bool:
        """
        Closes the log file and releases the card so nothing else can touch it.

        Runs to completion whatever fails on the way: a half-released card
        leaves the mount point in the VFS, and every later walk of the
        filesystem then blocks on a card nobody owns.

        :return: True if the card was released cleanly, False otherwise
        :rtype: bool
        """
        if self._state == DISCONNECTED:
            return True

        # Errors are collected and reported only once the card is released:
        # the receiver writes its err record back through write_record, and
        # that must find a finished state, not a half-closed file.
        failures: list = []

        if self._log_file is not None:
            try:
                self._log_file.flush()
            except OSError as e:
                failures.append(("unmount_flush", e.args[0] if e.args else 0))

            try:
                self._log_file.close()
            except OSError as e:
                failures.append(("unmount_close", e.args[0] if e.args else 0))

        clean_close: bool = self._driver.unmount(self._mount_point) and not failures

        self._log_file = None
        self._log_path = None
        self._card = None
        self._state = DISCONNECTED
        # Reset so the same error can be reported again after a remount.
        self._last_err = None

        for reason, code in failures:
            self._report_error(reason, code)

        return clean_close

    def remount(self) -> bool:
        """
        Unmounts, then mounts again.

        Every mount creates new SPI and Pin objects, which churns the heap,
        so use this to recover a card, not as a periodic refresh. From
        DEGRADED a plain mount() is enough.

        :return: True if CONNECTED afterwards
        :rtype: bool
        """
        self.unmount()
        return self.mount()
