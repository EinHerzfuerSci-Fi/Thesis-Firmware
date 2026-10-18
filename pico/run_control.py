"""
Run control: cmd start and stop, the run records, and the active profile.

The run says when, the profile how. A start command names a profile from the
image, or null for the default; it is loaded and validated before the run
begins, and a name the image does not have, or a profile that fails its
rules, is answered with ack rejected and starts nothing. The profile stays
fixed for the whole run: the loop reads its sample interval and builds its
capture cycle from RunControl.profile.

Records leave in the order of the data spec's examples. A start is acked
first, already inside the new run, then the run start record follows with
the profile actually used and its cfg. A stop is acked while the run is still
active, then the end record closes it. Every handler returns the records it
built, in that order; the caller stores and publishes them, the way
ErrorReporter does for err records.

A cmd arrives at least once (QoS 1), so the broker may deliver one again
after a lost PUBACK. Its ack is kept by cmd ID, and a cmd seen before is
answered with that same ack record instead of being run again. The repeat
carries the first one's seq, so the pipeline drops it as a duplicate, while
a laptop that missed the first ack still gets one.

The run ID comes from the run counter, written to flash before the first
record of the run. A counter that cannot secure a value refuses the run with
ack error and reports through on_error; reusing an unsecured ID would risk a
duplicate (dev, run).

No hardware is touched here, so this module runs under CPython and the tests
cover it.
"""

import json

import clock
import records
from config import RUN_CMD_IDS_KEPT, RUN_DUR_DEFAULT
from counters import CounterError
from datenspec_const import (
    ACT_START,
    ACT_STOP,
    END_DURATION,
    END_ERROR,
    END_MANUAL,
    EV_END,
    EV_START,
    F_ACT,
    F_CFG,
    F_CMD_ID,
    F_DUR,
    F_EV,
    F_ID,
    F_K,
    F_M,
    F_MSG,
    F_N_DATA,
    F_PROFILE,
    F_REASON,
    F_RES,
    F_RUN,
    F_SESSION,
    K_ACK,
    K_CMD,
    K_DATA,
    K_RUN,
    RES_ERROR,
    RES_OK,
    RES_REJECTED,
)
from run_profile import Profile, ProfileError

# err.module for everything this file reports.
MODULE: str = "run"

# Lengths of the five groups of a UUID, the data spec's id pattern.
_UUID_GROUPS = (8, 4, 4, 4, 12)
_HEX = "0123456789abcdef"


class RunRejected(Exception):
    """A run that must not start or stop now, with the reason as its message."""


class RunControl:
    """
    The device's one run: starts and ends it, and builds its records.

    :ivar profile: The active run's profile, or None outside a run
    :type profile: Profile | None
    """

    def __init__(
        self,
        run_counter,
        builder=None,
        now_ms=None,
        on_error=None,
        acks_kept: int = RUN_CMD_IDS_KEPT,
    ) -> None:
        """
        Binds the parts; nothing is read or written until a run starts.

        :param run_counter: The run counter, a FlashCounter or anything with
            next() that returns the new ID once it is on flash
        :param builder: Has build, start_run and end_run like RecordBuilder;
            the records module, i.e. the firmware's builder, if None
        :param now_ms: Milliseconds since boot; clock.now_ms if None
        :param on_error: Called as on_error(module, reason, code, state) for
            a run refused by the counter, like ErrorReporter; None to only
            refuse it
        :param acks_kept: How many cmd IDs, with their ack, are remembered
            to answer a redelivered cmd
        """
        self._counter = run_counter
        self._records = builder or records
        self._now_ms = now_ms or clock.now_ms
        self._on_error = on_error
        self.profile: Profile | None = None
        self._run: int | None = None
        self._dur: int | None = None
        self._started_ms: int = 0
        self._n_data: int = 0
        self._acks_kept: int = acks_kept
        # (cmd_id, ack record), oldest first.
        self._acks: list = []

    @property
    def run(self) -> int | None:
        """The active run's ID, or None outside a run."""
        return self._run

    # =================================================================
    # Commands
    # =================================================================

    def handle(self, payload) -> list:
        """
        Acts on one received cmd, as MQTT_Handler.take_cmd hands it out.

        A message that is no cmd, or whose id is not a UUID, cannot be acked
        (ack.cmd_id has to be one) and is dropped without a record. A cmd
        whose id was answered before is not run again; its ack is repeated.

        :param payload: The cmd as bytes, str or an already parsed dict
        :return: Records built, in the order they have to leave
        :rtype: list
        """
        cmd = _parse(payload)
        if cmd is None:
            return []
        cmd_id = cmd[F_ID]
        for seen_id, ack in self._acks:
            if seen_id == cmd_id:
                return [ack]
        act = cmd.get(F_ACT)
        try:
            if act == ACT_START:
                built = self._on_start(cmd, cmd_id)
            elif act == ACT_STOP:
                built = self._on_stop(cmd, cmd_id)
            else:
                raise RunRejected("unknown act {}".format(act))
        except RunRejected as e:
            built = [self._ack(cmd_id, RES_REJECTED, str(e))]
        self._keep_ack(cmd_id, built)
        return built

    def _keep_ack(self, cmd_id: str, built: list) -> None:
        """
        Remembers the ack of one cmd, dropping the oldest beyond the bound.

        :param cmd_id: id of the cmd
        :param built: The records handle built for it, the ack among them
        :return: None
        """
        for record in built:
            if record.get(F_K) == K_ACK:
                self._acks.append((cmd_id, record))
                if len(self._acks) > self._acks_kept:
                    self._acks.pop(0)
                return

    def _on_start(self, cmd: dict, cmd_id: str) -> list:
        """
        Handles cmd start: checks its fields, then starts the run.

        :param cmd: The parsed cmd
        :param cmd_id: Its id
        :return: Records built
        :rtype: list
        :raises RunRejected: If the cmd cannot start a run now
        """
        if cmd.get(F_RUN) is not None:
            raise RunRejected("run must be null for start")
        dur = cmd.get(F_DUR)
        if dur is not None and (
            isinstance(dur, bool) or not isinstance(dur, int) or dur <= 0
        ):
            raise RunRejected("dur must be a positive integer or null")
        session = cmd.get(F_SESSION)
        if session is not None and not _is_uuid(session):
            raise RunRejected("session must be a UUID or null")
        if F_PROFILE not in cmd:
            raise RunRejected("profile is required")
        return self.start(
            cmd[F_PROFILE],
            RUN_DUR_DEFAULT if dur is None else dur,
            session,
            cmd_id,
        )

    def _on_stop(self, cmd: dict, cmd_id: str) -> list:
        """
        Handles cmd stop: ends the active run if the cmd names it.

        :param cmd: The parsed cmd
        :param cmd_id: Its id
        :return: Records built
        :rtype: list
        :raises RunRejected: If the cmd does not name the active run
        """
        run = cmd.get(F_RUN)
        if self._run is None:
            raise RunRejected("no run active")
        if run != self._run:
            raise RunRejected("run {} is not the active run {}".format(run, self._run))
        return [self._ack(cmd_id, RES_OK, None)] + self.end(END_MANUAL, cmd_id)

    # =================================================================
    # Runs
    # =================================================================

    def start(
        self,
        profile: str | None = None,
        dur: int | None = RUN_DUR_DEFAULT,
        session: str | None = None,
        cmd_id: str | None = None,
    ) -> list:
        """
        Starts a run with a profile from the image.

        Without cmd_id the run is started on the device, and only the run
        start record is built; with it, the ack comes first.

        :param profile: Profile name; None for the default
        :param dur: Planned duration in seconds; None runs until stopped
        :param session: Session UUID, or None
        :param cmd_id: id of the cmd that starts the run, or None
        :return: Records built
        :rtype: list
        :raises RunRejected: If a run is active, or the profile is unknown or
            invalid
        """
        if self._run is not None:
            raise RunRejected("run {} already active".format(self._run))
        try:
            loaded = Profile.load(profile)
        except ProfileError as e:
            raise RunRejected("profile rejected: {}".format(e)) from e

        try:
            run_id = self._counter.next()
        except CounterError as e:
            if self._on_error is not None:
                self._on_error(MODULE, e.reason, e.code, None)
            if cmd_id is None:
                raise
            return [self._ack(cmd_id, RES_ERROR, "run counter: " + e.reason)]

        self._records.start_run(run_id)
        self._run = run_id
        self.profile = loaded
        self._dur = dur
        self._started_ms = self._now_ms()
        self._n_data = 0

        built = []
        if cmd_id is not None:
            built.append(self._ack(cmd_id, RES_OK, None))
        built.append(
            self._records.build(
                K_RUN,
                {
                    F_EV: EV_START,
                    F_DUR: dur,
                    F_SESSION: session,
                    F_CMD_ID: cmd_id,
                    F_PROFILE: loaded.name,
                    F_CFG: loaded.cfg(),
                },
            )
        )
        return built

    def end(self, reason: str, cmd_id: str | None = None) -> list:
        """
        Ends the active run with its end record.

        :param reason: END_DURATION, END_MANUAL or END_ERROR
        :param cmd_id: id of the cmd that stopped the run, or None
        :return: The run end record, or nothing outside a run
        :rtype: list
        """
        if self._run is None:
            return []
        record = self._records.build(
            K_RUN,
            {
                F_EV: EV_END,
                F_CMD_ID: cmd_id,
                F_REASON: reason,
                F_N_DATA: self._n_data,
            },
        )
        self._records.end_run()
        self._run = None
        self.profile = None
        return [record]

    def fail(self) -> list:
        """
        Ends the active run because the firmware cannot carry it on.

        :return: The run end record, or nothing outside a run
        :rtype: list
        """
        return self.end(END_ERROR)

    def tick(self) -> list:
        """
        Ends the run once its planned duration has elapsed.

        :return: The run end record, or nothing
        :rtype: list
        """
        if self._run is None or self._dur is None:
            return []
        if self._now_ms() - self._started_ms < self._dur * 1000:
            return []
        return self.end(END_DURATION)

    def data(self, m: dict, up_ms: int | None = None) -> dict:
        """
        Builds one data record of the active run and counts it for n_data.

        :param m: The measurements
        :param up_ms: Time of the measurement in ms since boot; now if None
        :return: The record
        :rtype: dict
        :raises ValueError: Outside a run
        """
        if self._run is None:
            raise ValueError("data outside a run")
        record = self._records.build(K_DATA, {F_M: m}, up_ms)
        self._n_data += 1
        return record

    def _ack(self, cmd_id: str, res: str, msg: str | None) -> dict:
        """
        Builds the ack of one cmd.

        :param cmd_id: id of the cmd
        :param res: RES_OK, RES_REJECTED or RES_ERROR
        :param msg: Detail for rejected and error, None for ok
        :return: The record
        :rtype: dict
        """
        return self._records.build(K_ACK, {F_CMD_ID: cmd_id, F_RES: res, F_MSG: msg})


def _parse(payload) -> dict | None:
    """
    Reads a cmd far enough to ack it.

    :param payload: bytes, str or dict
    :return: The cmd, or None if it is none or has no UUID id
    :rtype: dict | None
    """
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = payload.decode()
        except UnicodeError:
            return None
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return None
    if not isinstance(payload, dict) or payload.get(F_K) != K_CMD:
        return None
    if not _is_uuid(payload.get(F_ID)):
        return None
    return payload


def _is_uuid(value) -> bool:
    """
    Whether value matches the data spec's lowercase UUID pattern.

    :param value: Anything
    :return: True for a string of five hex groups 8-4-4-4-12
    :rtype: bool
    """
    if not isinstance(value, str):
        return False
    groups = value.split("-")
    if len(groups) != len(_UUID_GROUPS):
        return False
    for group, length in zip(groups, _UUID_GROUPS):
        if len(group) != length or any(ch not in _HEX for ch in group):
            return False
    return True
