"""
The receiver of every module's errors: turns them into err records.

Storage and the MQTT uplink cannot build a record, they have no dev, boot or
seq. Both report through on_error(module, reason, code, state) instead, and
ErrorReporter is what the firmware passes there. It puts the header on with
the record builder, stores the record with flush, since an err record is one
whose loss damages the evaluation, and publishes exactly the stored line.

Storage and the uplink each take on_error at construction, while the reporter
needs both to deliver; attach() closes that circle after all three exist.

Recursion. Each module guards its own on_error: an error it hits while the
reporter is handling one of its errors is counted in its errors_suppressed,
not reported. So the reporter needs no guard of its own, and nesting is
bounded by the number of modules. A cross-module error is still reported:
if the card fails while the err record of a broker failure is written, that
is a new fact about the card and gets its own err record, which then goes
out on the stream only, the card having just failed.

Usage, once per boot after records.init:

    reporter = ErrorReporter()
    store = Storage(on_error=reporter)
    uplink = MQTT_Handler(on_error=reporter)
    reporter.attach(store, uplink)
"""

import records
from datenspec_const import K_ERR


class ErrorReporter:
    """Builds, stores and publishes one err record per reported error."""

    def __init__(self, build=None) -> None:
        """
        Creates a reporter that only prints until attach() is called.

        :param build: Called as build(kind, body) for the complete record;
            records.build if None. The tests pass a RecordBuilder's build.
        """
        self._build = build or records.build
        self._store = None
        self._uplink = None
        self._dropped: int = 0

    def attach(self, store=None, uplink=None) -> None:
        """
        Connects the reporter to where err records go.

        :param store: The Storage that keeps and serialises them; while None,
            errors are only printed
        :param uplink: The MQTT_Handler that publishes them, or None
        :return: None
        """
        self._store = store
        self._uplink = uplink

    @property
    def dropped(self) -> int:
        """Errors that never became a stored or published err record."""
        return self._dropped

    def __call__(self, module: str, reason: str, code: int, state: str | None) -> None:
        """
        on_error for Storage and MQTT_Handler: reports one error.

        Always prints first, so the console shows the error even when the
        record cannot be built: before records.init, or with every exception
        caught here rather than in the module that reported it.

        :param module: err.module
        :param reason: err.reason
        :param code: err.code
        :param state: err.state, the module's wire state, or None
        :return: None
        """
        print("err {} {} {} {}".format(module, reason, code, state))
        try:
            record: dict = self._build(
                K_ERR,
                {"module": module, "reason": reason, "code": code, "state": state},
            )
        except (RuntimeError, ValueError) as e:
            self._dropped += 1
            print("errors: no err record:", repr(e))
            return

        # Storage serialises; without it there is no line to publish either.
        # It exists even without a card, buffering in flash and RAM.
        line: str | None = None
        if self._store is not None:
            line = self._store.write_record(record, flush=True)
        if line is None:
            self._dropped += 1
            return
        if self._uplink is not None:
            self._uplink.publish(K_ERR, line)
