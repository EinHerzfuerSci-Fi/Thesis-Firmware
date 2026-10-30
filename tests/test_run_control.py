"""
Run control: cmd start and stop answered as the data spec 0.4.0 asks, the
profile a start names is the one the run measures with, and every record
built passes the spec.
"""

import json
from pathlib import Path

import profiles
import pytest
from counters import CounterError
from datenspec.models import parse_laptop_message, parse_record
from records import RecordBuilder
from run_control import RunControl, RunRejected
from run_profile import Profile

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = REPO_ROOT / "Thesis-Datenspec" / "examples" / "valid"

DEV = "e6614104032b5a2c"
FW = "1.0.0+f33c1c4"
CMD_ID = "3f2b8c1e-6d4a-4e2f-9b1a-7c5d0e8f2a91"
STOP_ID = "5e9d2a7c-8b1f-4d3e-a6c2-0f4b8e7d1a35"
SESSION = "a0c4e7b2-1f3d-4c8e-8a6b-2d9f5e1c3b70"


def step(ill, gap_ms, settle_ms, delay_ms, on_ms):
    """One entry of cfg.capture.captures."""
    return {
        "ill": ill,
        "gap_ms": gap_ms,
        "settle_ms": settle_ms,
        "delay_ms": delay_ms,
        "on_ms": on_ms,
    }


# A second profile next to the default, with its own interval and sequence.
FAST = {
    "sample_interval_s": 2,
    "settle_ms": 10,
    "on_ms": 170,
    "captures": [
        {
            "ill": "dark",
            "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
            "gain": 5,
            "atime": 29,
            "astep": 599,
        },
        {
            "ill": "nir",
            "led": {"nir": 1.0, "blue": 0.0, "vis": 0.0},
            "gain": 5,
            "atime": 29,
            "astep": 599,
        },
    ],
}


class Clock:
    def __init__(self, now: int = 0):
        self.now = now

    def __call__(self) -> int:
        return self.now


class Counter:
    """The run counter: hands out 7, 8, ... or fails when told to."""

    def __init__(self, first: int = 7):
        self.value = first
        self.error = None

    def next(self) -> int:
        if self.error is not None:
            raise self.error
        value = self.value
        self.value += 1
        return value


def start_cmd(**overrides) -> dict:
    cmd = {
        "v": 2,
        "k": "cmd",
        "id": CMD_ID,
        "act": "start",
        "dur": 3600,
        "session": SESSION,
        "profile": None,
        "run": None,
        "ts": 1759140059.412,
    }
    cmd.update(overrides)
    return cmd


def stop_cmd(run: int, **overrides) -> dict:
    cmd = {
        "v": 2,
        "k": "cmd",
        "id": STOP_ID,
        "act": "stop",
        "dur": None,
        "session": None,
        "profile": None,
        "run": run,
        "ts": 1759143810.0,
    }
    cmd.update(overrides)
    return cmd


def check(record: dict) -> None:
    """What every generated record has to pass: the Datenspec, nothing extra."""
    parse_record(json.dumps(record), forbid_extra=True)


@pytest.fixture
def two_profiles(monkeypatch):
    monkeypatch.setitem(profiles.PROFILES, "fast", FAST)


@pytest.fixture
def clock():
    return Clock(60_000)


@pytest.fixture
def counter():
    return Counter()


@pytest.fixture
def builder(clock):
    return RecordBuilder(DEV, FW, 3, now_ms=clock)


@pytest.fixture
def control(counter, builder, clock):
    return RunControl(counter, builder, now_ms=clock)


class TestCommandsAreSpec:
    """The cmds these tests send are themselves valid 0.4.0 cmds."""

    @pytest.mark.parametrize(
        "cmd",
        [start_cmd(), start_cmd(profile="fast", dur=None, session=None), stop_cmd(7)],
    )
    def test_valid(self, cmd):
        parse_laptop_message(json.dumps(cmd), forbid_extra=True)


class TestStart:
    def test_null_profile_runs_the_default(self, control):
        ack, start = control.handle(json.dumps(start_cmd()).encode())
        assert ack["k"] == "ack" and ack["res"] == "ok" and ack["msg"] is None
        assert ack["cmd_id"] == CMD_ID and ack["run"] == 7
        assert start["k"] == "run" and start["ev"] == "start"
        assert start["profile"] == profiles.DEFAULT
        assert control.profile.name == profiles.DEFAULT
        check(ack)
        check(start)

    def test_start_record(self, control):
        start = control.handle(start_cmd())[1]
        assert start["run"] == 7
        assert start["dur"] == 3600
        assert start["session"] == SESSION
        assert start["cmd_id"] == CMD_ID
        assert start["cfg"] == {
            "sample_interval_ms": 5000,
            "capture": {
                "captures": [
                    step("dark", 100, 0, 0, 0),
                    step("nir", 100, 20, 0, 1020),
                    step("dark", 100, 0, 0, 0),
                    step("blue", 100, 20, 0, 170),
                    step("vis", 100, 20, 0, 170),
                ],
                "gain_control": {"mode": "fixed", "stages": None},
            },
        }

    def test_ack_comes_first(self, control):
        ack, start = control.handle(start_cmd())
        assert ack["seq"] == 0 and start["seq"] == 0
        assert (ack["k"], start["k"]) == ("ack", "run")

    def test_named_profile_is_used(self, control, two_profiles):
        records = control.handle(start_cmd(profile="fast"))
        start = records[1]
        assert start["profile"] == "fast"
        assert start["cfg"] == {
            "sample_interval_ms": 2000,
            "capture": {
                "captures": [step("dark", 20, 0, 0, 0), step("nir", 20, 10, 0, 170)],
                "gain_control": {"mode": "fixed", "stages": None},
            },
        }
        assert control.profile.name == "fast"
        assert control.profile.sample_interval_s == 2
        assert control.profile.sequence == ["dark", "nir"]
        for record in records:
            check(record)

    def test_cfg_is_the_loaded_profile_in_ms(self, control):
        start = control.handle(start_cmd())[1]
        p = Profile.load()
        assert start["cfg"]["sample_interval_ms"] == p.sample_interval_s * 1000
        assert start["cfg"] == p.cfg()

    def test_null_dur_takes_the_configured_default(self, control, monkeypatch):
        monkeypatch.setattr("run_control.RUN_DUR_DEFAULT", 900)
        start = control.handle(start_cmd(dur=None))[1]
        assert start["dur"] == 900
        check(start)

    def test_started_on_the_device(self, control):
        (start,) = control.start()
        assert start["cmd_id"] is None
        assert start["profile"] == profiles.DEFAULT
        check(start)


class TestStartRejected:
    def assert_rejected(self, control, counter, records, text):
        (ack,) = records
        assert ack["k"] == "ack" and ack["res"] == "rejected"
        assert ack["cmd_id"] == CMD_ID
        assert text in ack["msg"]
        assert ack["run"] is None
        assert control.run is None and control.profile is None
        assert counter.value == 7, "no run ID used up"
        check(ack)

    def test_unknown_profile(self, control, counter):
        records = control.handle(start_cmd(profile="turbidity"))
        self.assert_rejected(control, counter, records, "turbidity")

    def test_invalid_profile(self, control, counter, monkeypatch):
        broken = dict(FAST, captures=FAST["captures"][1:])  # no dark capture
        monkeypatch.setitem(profiles.PROFILES, "broken", broken)
        records = control.handle(start_cmd(profile="broken"))
        self.assert_rejected(control, counter, records, "dark")

    def test_invalid_default_profile(self, control, counter, monkeypatch):
        monkeypatch.setattr(profiles, "DEFAULT", "missing")
        records = control.handle(start_cmd())
        self.assert_rejected(control, counter, records, "missing")

    def test_missing_profile_field(self, control, counter):
        cmd = start_cmd()
        del cmd["profile"]
        records = control.handle(cmd)
        self.assert_rejected(control, counter, records, "profile")

    @pytest.mark.parametrize(
        ("field", "value"),
        [("dur", 0), ("dur", True), ("dur", 1.5), ("session", "x"), ("run", 3)],
    )
    def test_bad_field(self, control, counter, field, value):
        records = control.handle(start_cmd(**{field: value}))
        self.assert_rejected(control, counter, records, field)

    def test_start_while_active(self, control, counter):
        control.handle(start_cmd())
        (ack,) = control.handle(start_cmd(id=STOP_ID))
        assert ack["res"] == "rejected" and "run 7 already active" in ack["msg"]
        assert control.run == 7
        check(ack)

    def test_device_start_raises(self, control):
        with pytest.raises(RunRejected):
            control.start("turbidity")


class TestCounterFailure:
    def test_ack_error_and_err_reported(self, counter, builder, clock):
        reported = []
        control = RunControl(
            counter, builder, now_ms=clock, on_error=lambda *a: reported.append(a)
        )
        counter.error = CounterError("write failed", 5)
        (ack,) = control.handle(start_cmd())
        assert ack["res"] == "error" and "write failed" in ack["msg"]
        assert control.run is None
        assert reported == [("run", "write failed", 5, None)]
        check(ack)


class TestUnackable:
    @pytest.mark.parametrize(
        "payload",
        [
            b"not json",
            b"\xff",
            b"[]",
            json.dumps(start_cmd(k="tag")),
            json.dumps(start_cmd(id="not-a-uuid")),
            json.dumps(start_cmd(id=CMD_ID.upper())),
        ],
    )
    def test_dropped(self, control, payload):
        assert control.handle(payload) == []
        assert control.run is None


class TestStop:
    def test_stop_ends_the_run(self, control, clock):
        control.handle(start_cmd())
        control.data({"ds18b20": None, "dht22": None, "tcs3448": None})
        clock.now += 5000
        ack, end = control.handle(stop_cmd(7))
        assert ack["res"] == "ok" and ack["cmd_id"] == STOP_ID and ack["run"] == 7
        assert end["ev"] == "end" and end["reason"] == "manual"
        assert end["cmd_id"] == STOP_ID and end["n_data"] == 1 and end["run"] == 7
        assert control.run is None and control.profile is None
        check(ack)
        check(end)

    def test_stop_of_another_run(self, control):
        control.handle(start_cmd())
        (ack,) = control.handle(stop_cmd(8))
        assert ack["res"] == "rejected" and control.run == 7
        check(ack)

    def test_stop_outside_a_run(self, control):
        (ack,) = control.handle(stop_cmd(7))
        assert ack["res"] == "rejected" and ack["run"] is None
        check(ack)


class TestRedelivery:
    """A cmd the broker delivers again (QoS 1) runs once; its ack repeats."""

    def test_start_runs_once(self, control, counter):
        ack, start = control.handle(start_cmd())
        assert control.handle(start_cmd()) == [ack]
        assert control.run == 7 and counter.value == 8

    def test_stop_runs_once(self, control):
        control.handle(start_cmd())
        ack, _ = control.handle(stop_cmd(7))
        control.handle(start_cmd(id="7c1e4b9a-2d3f-4a5e-8b6c-9d0e1f2a3b4c"))
        assert control.handle(stop_cmd(7)) == [ack]
        assert control.run == 8

    def test_rejected_repeats_rejected(self, control):
        (ack,) = control.handle(stop_cmd(7))
        control.handle(start_cmd())
        assert control.handle(stop_cmd(7)) == [ack]
        assert control.run == 7

    def test_repeat_is_a_duplicate_to_the_pipeline(self, control):
        ack, _ = control.handle(start_cmd())
        (again,) = control.handle(start_cmd())
        assert again["seq"] == ack["seq"] and again["boot"] == ack["boot"]

    def test_oldest_id_is_forgotten(self, counter, builder, clock):
        control = RunControl(counter, builder, now_ms=clock, acks_kept=2)
        ids = [f"00000000-0000-4000-8000-00000000000{i}" for i in range(3)]
        first = control.handle(stop_cmd(1, id=ids[0]))
        for cmd_id in ids[1:]:
            control.handle(stop_cmd(1, id=cmd_id))
        again = control.handle(stop_cmd(1, id=ids[0]))
        assert again[0]["seq"] != first[0]["seq"]


class TestDuration:
    def test_ends_once_elapsed(self, control, clock):
        control.handle(start_cmd(dur=10))
        clock.now += 9_999
        assert control.tick() == []
        clock.now += 1
        (end,) = control.tick()
        assert end["reason"] == "duration" and end["cmd_id"] is None
        assert control.run is None
        check(end)

    def test_unlimited_never_ends(self, control, clock):
        control.handle(start_cmd(dur=None))
        clock.now += 10**9
        assert control.tick() == []

    def test_fail(self, control):
        control.start()
        (end,) = control.fail()
        assert end["reason"] == "error"
        check(end)


class TestData:
    def test_counts_and_validates(self, control):
        m = {"ds18b20": None, "dht22": None, "tcs3448": None}
        control.handle(start_cmd())
        records = [control.data(m) for _ in range(3)]
        assert [r["seq"] for r in records] == [0, 1, 2]
        for record in records:
            check(record)

    def test_outside_a_run(self, control):
        with pytest.raises(ValueError):
            control.data({})
