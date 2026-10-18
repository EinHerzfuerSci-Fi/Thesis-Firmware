"""
log records instead of print: one call reaches the console, the card and the stream.

log(lvl, module, msg, ctx) prints the message and, from info upwards, builds
a log record with the record builder and hands it to the emit the app
attaches, which stores it and publishes exactly the stored line. debug stays
on the console: it is for the bench, and a debug line every cycle would
cost card space and airtime for nothing the evaluation reads.

Errors are not logged here. A failure of a module is an err record, built by
ErrorReporter with a code and the module's state; log is for what happened
on the way: boot complete, a sensor back, a profile in use.

Before attach, and before records.init, a message is printed only. log never
raises for a record it could not deliver: losing a log line must not cost a
sample.

Usage, once per boot after records.init and once storage and uplink exist:

    log.attach(emit)
    log.log(LVL_INFO, "app", "boot complete", {"reset_cause": cause})
"""

import records
from datenspec_const import (
    F_CTX,
    F_LVL,
    F_MODULE,
    F_MSG,
    K_LOG,
    LVL_DEBUG,
    LVL_ERROR,
    LVL_INFO,
    LVL_WARN,
)

LEVELS = (LVL_DEBUG, LVL_INFO, LVL_WARN, LVL_ERROR)


class Logger:
    """Prints every message and turns those above debug into log records."""

    def __init__(self, build=None) -> None:
        """
        Creates a logger that only prints until attach() is called.

        :param build: Called as build(kind, body) for the complete record;
            records.build if None. The tests pass a RecordBuilder's build.
        """
        self._build = build or records.build
        self._emit = None
        self._busy: bool = False
        self._dropped: int = 0

    def attach(self, emit) -> None:
        """
        Connects the logger to where its records go.

        :param emit: Called with a list of records, stores and publishes
            them in that order; the app's emit
        :return: None
        """
        self._emit = emit

    @property
    def dropped(self) -> int:
        """Messages above debug that never became a log record."""
        return self._dropped

    def __call__(
        self, lvl: str, module: str, msg: str, ctx: dict | None = None
    ) -> None:
        """
        Logs one message.

        A message logged while the logger is delivering another one, from
        somewhere inside storage or the uplink, is printed only, so a log
        call can never recurse into itself.

        :param lvl: One of LVL_DEBUG, LVL_INFO, LVL_WARN, LVL_ERROR
        :param module: The firmware module the message comes from
        :param msg: Human-readable message
        :param ctx: Structured context as key/value pairs, or None
        :return: None
        :raises ValueError: On an lvl the data spec does not know
        """
        if lvl not in LEVELS:
            raise ValueError("unknown log level " + str(lvl))
        if ctx is None:
            print("{} {}: {}".format(lvl, module, msg))
        else:
            print("{} {}: {} {}".format(lvl, module, msg, ctx))

        if lvl == LVL_DEBUG or self._emit is None:
            return
        if self._busy:
            self._dropped += 1
            return

        self._busy = True
        try:
            record: dict = self._build(
                K_LOG, {F_LVL: lvl, F_MODULE: module, F_MSG: msg, F_CTX: ctx}
            )
            self._emit([record])
        except (RuntimeError, ValueError) as e:
            self._dropped += 1
            print("log: no log record:", repr(e))
        finally:
            self._busy = False


# The firmware's logger; every module logs through log().
_logger = Logger()


def attach(emit) -> None:
    """Connects the firmware's logger to the app's emit, see Logger.attach."""
    _logger.attach(emit)


def log(lvl: str, module: str, msg: str, ctx: dict | None = None) -> None:
    """
    Logs one message with the firmware's logger.

    :param lvl: One of LVL_DEBUG, LVL_INFO, LVL_WARN, LVL_ERROR
    :param module: The firmware module the message comes from
    :param msg: Human-readable message
    :param ctx: Structured context as key/value pairs, or None
    :return: None
    """
    _logger(lvl, module, msg, ctx)
