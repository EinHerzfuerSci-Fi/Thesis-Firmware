"""
The record builder: the one place that puts a header on a record.

Every Pico record carries the nine header fields of the Datenspec (v, k, dev,
fw, boot, run, seq, up, ts) followed by its kind's body. RecordBuilder owns
the state behind them: the device's identity, the boot and the active run,
and one seq counter per kind. data counts per run and restarts at 0 with
every run; every other kind counts per boot. That makes (dev, run, seq) the
key of a data record and (dev, boot, k, seq) the key of all others.

build returns a dict, not a line. Storage serialises it exactly once and
hands back the line, which is then published, so the card and the stream
carry the same bytes.

Usage: init() once at boot, after the boot counter and before the first
record; build() for every record; start_run() before a run's start record
and end_run() after its end record.

up: time stays an int in milliseconds until _seconds turns it into the
header's float. The production image (boards/THESIS_PICO2_W) uses double
floats, which keep millisecond resolution for centuries. The stock rp2 port
uses single precision, whose neighbouring values are less than 1 ms apart
only below 16 384 s (about 4.5 h): a dev device on the official image writes
up at about 2 ms resolution after that. Doubles sometimes print with a
rounding tail (86400.12300000001); that is the same value, one byte longer.
"""

import clock
from datenspec_const import K_DATA, SCHEMA_VERSION

_INF = float("inf")


def _no_ts(up_ms: int) -> int | None:
    """Default wall clock: never synchronised, so ts is always null."""
    return None


def _seconds(ms: int) -> float:
    """
    Converts milliseconds since boot into the header's up in seconds.

    :param ms: Milliseconds since boot
    :return: Seconds since boot
    :rtype: float
    """
    return ms / 1000


def _clean(value):
    """
    Replaces NaN and infinite floats with None, recursively and in place.

    MicroPython's json writes them as bare nan and inf without raising,
    which is not valid JSON. A failed reading is null in the Datenspec, so
    None is also the right value.

    :param value: A body or any value inside one
    :return: value, or None if it was a NaN or infinite float
    """
    if isinstance(value, float):
        if value != value or value == _INF or value == -_INF:
            return None
        return value
    if isinstance(value, dict):
        for key in value:
            value[key] = _clean(value[key])
    elif isinstance(value, list):
        for i in range(len(value)):
            value[i] = _clean(value[i])
    return value


class RecordBuilder:
    """Builds complete records: header from its own state, body from the caller."""

    def __init__(self, dev: str, fw: str, boot: int, now_ms=None, unix_s=None) -> None:
        """
        Creates the builder for one boot.

        :param dev: Hardware ID, 16 lowercase hex characters
        :param fw: Firmware version, SemVer, e.g. from version.FW_VERSION
        :param boot: This boot's value from the boot counter
        :param now_ms: Milliseconds since boot; clock.now_ms if None
        :param unix_s: Wall clock: Unix seconds at a given up in ms, or None
            while unsynchronised. Always None if not given.
        """
        self._dev: str = dev
        self._fw: str = fw
        self._boot: int = boot
        self._now_ms = now_ms or clock.now_ms
        self._unix_s = unix_s or _no_ts
        self._run: int | None = None
        # Next seq per kind. data is reset by start_run, the rest live as
        # long as the boot.
        self._seq: dict = {}

    @property
    def run(self) -> int | None:
        """The active run's ID, or None outside a run."""
        return self._run

    def start_run(self, run_id: int) -> None:
        """
        Enters a run: from now on every record carries run_id.

        Call it before building the run's start record, with the value the
        run counter has already written to flash. data seq restarts at 0.

        :param run_id: The new run's ID from the run counter
        :return: None
        """
        self._run = run_id
        self._seq[K_DATA] = 0

    def end_run(self) -> None:
        """
        Leaves the run: from now on records carry run null.

        Call it after building the run's end record, which still belongs to
        the run.

        :return: None
        """
        self._run = None

    def build(self, kind: str, body: dict, up_ms: int | None = None) -> dict:
        """
        Puts the header on body and returns the complete record.

        body is taken over: NaN and infinite floats in it are replaced with
        None in place. seq is used up even if the record is dropped later;
        the pipeline sees that as a gap, which the Datenspec allows.

        :param kind: k, one of the K_* record kinds
        :param body: The kind's fields; no header field among them
        :param up_ms: Time of the measurement or event in ms since boot;
            now if None. ts is derived from the same instant.
        :return: The record, header first
        :rtype: dict
        :raises ValueError: data outside a run, or body sets a header field
        """
        if kind == K_DATA and self._run is None:
            raise ValueError("data outside a run")
        if up_ms is None:
            up_ms = self._now_ms()

        seq: int = self._seq.get(kind, 0)
        self._seq[kind] = seq + 1

        record: dict = {
            "v": SCHEMA_VERSION,
            "k": kind,
            "dev": self._dev,
            "fw": self._fw,
            "boot": self._boot,
            "run": self._run,
            "seq": seq,
            "up": _seconds(up_ms),
            "ts": self._unix_s(up_ms),
        }
        for key in body:
            if key in record:
                raise ValueError("body sets header field " + key)
            record[key] = _clean(body[key])
        return record


# The firmware's builder, set by init.
_builder: RecordBuilder | None = None


def init(dev: str, fw: str, boot: int, now_ms=None, unix_s=None) -> RecordBuilder:
    """
    Creates the firmware's builder; once per boot, before the first record.

    :param dev: Hardware ID, config.DEVICE_ID
    :param fw: Firmware version, version.FW_VERSION
    :param boot: This boot's value from the boot counter
    :param now_ms: Milliseconds since boot; clock.now_ms if None
    :param unix_s: Wall clock at a given up in ms, see RecordBuilder
    :return: The builder, also used by build, start_run and end_run
    :rtype: RecordBuilder
    """
    global _builder
    _builder = RecordBuilder(dev, fw, boot, now_ms, unix_s)
    return _builder


def _get() -> RecordBuilder:
    """The firmware's builder; init has to have run."""
    if _builder is None:
        raise RuntimeError("records.init not called")
    return _builder


def build(kind: str, body: dict, up_ms: int | None = None) -> dict:
    """
    Builds a complete record with the firmware's builder.

    :param kind: k, one of the K_* record kinds
    :param body: The kind's fields; no header field among them
    :param up_ms: Time of the measurement or event in ms since boot
    :return: The record, header first
    :rtype: dict
    """
    return _get().build(kind, body, up_ms)


def start_run(run_id: int) -> None:
    """Enters a run with the firmware's builder, see RecordBuilder.start_run."""
    _get().start_run(run_id)


def end_run() -> None:
    """Leaves the run with the firmware's builder, see RecordBuilder.end_run."""
    _get().end_run()
