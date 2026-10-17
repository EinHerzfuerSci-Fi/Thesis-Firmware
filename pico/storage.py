"""
Handels the storgae of Data on the micro SD-Card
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

_EEXIST: int = const(17)
_ENOMEM: int = const(12)
_EINVAL: int = const(22)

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
# Storage Class
# =====================================================================


class Storage:
    """
    Class that handles the on device Storage to the SD-Card and RAM Buffer.
    """

    def __init__(
        self,
        driver=sd_driver,
        mount_point: str = SD_MOUNT_POINT,
        on_Event: bool = True,
        buffer_cap: int = LOG_BUFFER_RECORDS,
        buffer_bytes: int = LOG_BUFFER_BYTES,
    ):
        self._driver = driver
        self._mount_point: str = mount_point
        self._on_Event: bool = on_Event
        self._buffer_cap: int = buffer_cap
        self._buffer_max_bytes: int = buffer_bytes

        self.uplink_status = False
        """Status of the MQTT Uplink."""

        self._state: int = DISCONNECTED
        self._card = None
        self._log_file = None
        """Python Object that represents the log file"""
        self._log_path: str | None = None
        """Path to the log file. Given as a string."""

        self._buffer: list = []
        """Serialised lines not yet on the card, oldest first, any kind."""
        self._buffer_bytes: int = 0
        """Sum of the line lengths in _buffer, kept in step with it."""
        self._dropped: int = 0
        """Lines discarded from a full buffer since this object was created."""
        self._dropped_since_drain: int = 0
        """Lines discarded in the current outage, reported by the next drain."""

        self._records_since_last_flush: int = 0
        self._last_flush_time: int = time.time()
        self._last_err: str | None = None

    # Class Lifecycle functions
    def __enter__(self):
        self.mount()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.unmount()
        return False  # to never suppress exceptions here

    # Class reports
    def __repr__(self) -> str:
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
    def _next_log_path() -> str:
        names = sorted(n for n in os.listdir(LOG_DIR) if n.endswith(".jsonl"))
        if names:
            newest = LOG_DIR + "/" + names[-1]
            if os.stat(newest)[6] < LOG_ROTATE_BYTES:
                return newest
            return LOG_DIR + "/{:05d}.jsonl".format(int(names[-1][:5]) + 1)
        return LOG_DIR + "/00000.jsonl"

    def _record_error(self, reason: str, error_code: int) -> None:
        """
        Records an error event with associated reason, error code, and metadata.

        Every error is printed. Only the first of a run of identical errors
        goes into the buffer, so a card that fails the same way on every
        write costs one line, not one per record.

        :param reason: A string describing the reason for the error.
        :param error_code: A numerical code representing the error type.
        :return: None
        """
        error_line: str = self._error_line(reason, error_code)
        error_key = "{}:{}".format(reason, error_code)
        if self._last_err != error_key:
            self._last_err = error_key
            self._buffer_line(error_line)

    def _error_line(self, reason: str, error_code: int) -> str:
        """Builds and prints one error line without storing it anywhere."""
        error_line: str = _dumps(
            {
                "ts": time.time(),
                "lvl": "err",
                "reason": reason,
                "code": error_code,
                "state": self.state_name,
            }
        )
        print(error_line)
        return error_line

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

        :param reason: why the degradation happened
        :param error_code: what error code was returned
        :return: None
        """
        if self._state != DEGRADED:
            self._state = DEGRADED
            # trying to close the log file
            if self._log_file is not None:
                try:
                    self._log_file.close()
                except OSError:
                    # This error is ignored, because of the position of this
                    # function in the an error lifecycle
                    pass

            # releasing the sd-card objects
            self._driver.unmount(self._mount_point)
            self._log_file = None
            self._log_path = None
            self._card = None

        self._record_error(reason, error_code)

    def _flush_if_due(self) -> bool:
        """Flushes the log file if it is due to be flushed.

        Either because of the amount of records or time since the last flush.

        :return: True if the log file was flushed, False otherwise.
        :rtype: bool
        """
        current_flush_policy = flush_policy(self.uplink_status)
        if (
            self._records_since_last_flush >= current_flush_policy[0]
            or time.time() - self._last_flush_time >= current_flush_policy[1]
        ):
            self._flush()
            return True

        return False

    def _flush(self) -> None:
        """Pushes the log file to the card and restarts both flush bounds."""
        self._log_file.flush()
        self._records_since_last_flush = 0
        self._last_flush_time = time.time()

    def _rotate_if_needed(self):
        pass

    def _write_line(self, line: str):
        # One write call per record: a power cut then leaves at most one
        # partial line, never a complete line without its newline.
        self._log_file.write(line + "\n")

    def _drain_buffers(self) -> bool:
        """
        Replays the RAM buffer into the log file in arrival order and clears it.

        If lines were dropped during the outage, the replay opens with one
        error line saying how many: the gap it explains sits right before
        the oldest surviving line. It is written straight to the card, never
        buffered, so it cannot be dropped in turn.

        If the card fails halfway, the whole buffer is kept and replayed
        again on the next mount. The lines that did land are then on the
        card twice, which the pipeline resolves by (dev, boot, k, seq).

        :return: True if the buffer reached the card, False on degradation
        :rtype: bool
        """
        if self._state != CONNECTED:
            return False

        if not self._buffer and not self._dropped_since_drain:
            return True

        try:
            if self._dropped_since_drain:
                self._write_line(
                    self._error_line(
                        "buffer_overflow: {} lines dropped".format(
                            self._dropped_since_drain
                        ),
                        _ENOMEM,
                    )
                )
            for line in self._buffer:
                self._write_line(line)
            self._flush()
        except OSError as e:
            self._degrade("drain", e.args[0] if e.args else 0)
            return False

        self._buffer = []
        self._buffer_bytes = 0
        self._dropped_since_drain = 0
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
            self._record_error("serialise", _EINVAL)
            return None

        self._write(line, flush)
        return line

    # State
    @property
    def state(self) -> int:
        """
        Property that returns the current state of the SD-Card.
        :return: state
        :rtype: int
        """
        return self._state

    @property
    def state_name(self) -> str:
        """
        Property that returns the current name of the state of the SD-Card.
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

    # SD Card Lifecycle functions

    def mount(self) -> bool:
        """
        Attempts to mount the file system by initializing the driver with the
        specified mount point. Updates the state to indicate success or failure.

        If the file system is already in a mounted state, it returns immediately
        with a success status.

        :return: True if the file system is successfully mounted, False if the
            operation fails.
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
            pe = "open_file"
            self._log_file = open(self._log_path, "a")
        except OSError as e:
            self._degrade(pe, e.args[0] if e.args else 0)
            return False

        self._state = CONNECTED
        # Reset of last error as we are in a good state again and
        # to allow the same error to be reported again.
        self._last_err = None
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

        clean_close: bool = True

        if self._log_file is not None:
            try:
                self._log_file.flush()
            except OSError as e:
                clean_close = False
                self._record_error("unmount_flush", e.args[0] if e.args else 0)

            try:
                self._log_file.close()
            except OSError as e:
                clean_close = False
                self._record_error("unmount_close", e.args[0] if e.args else 0)

        if not self._driver.unmount(self._mount_point):
            clean_close = False

        self._log_file = None
        self._log_path = None
        self._card = None
        self._state = DISCONNECTED
        # Reset so the same error can be reported again after a remount.
        self._last_err = None

        return clean_close

    def remount(self) -> bool:
        """
        Remounting of the SD-Card if it is already mounted, else mounting.

        Each time the SD-Card is mounted, new SPI and PIN Objects are created.
        Wich leads to heap churn and possible Memory Errors.

        :return: A boolean value indicating whether the remount operation
            was successful. Returns True if remounting succeeds, otherwise False.
        :rtype: bool
        """
        self.unmount()
        return self.mount()
