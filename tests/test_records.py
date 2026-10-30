import json
import math
from pathlib import Path

import datenspec_const as dc
import pytest
import records
from datenspec.models import parse_record
from records import RecordBuilder

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = REPO_ROOT / "Thesis-Datenspec" / "examples" / "valid"

DEV = "e6614104032b5a2c"
FW = "1.0.0+f33c1c4"
HEADER = ("v", "k", "dev", "fw", "boot", "run", "seq", "up", "ts")
PICO_KINDS = ("ack", "alert", "data", "err", "info", "log", "run", "tele")


class Clock:
    def __init__(self, now: int = 0):
        self.now = now

    def __call__(self) -> int:
        return self.now


def examples(kind: str) -> list[dict]:
    lines = (EXAMPLES / f"{kind}.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def body(record: dict) -> dict:
    return {k: v for k, v in record.items() if k not in HEADER}


def rebuild(builder: RecordBuilder, example: dict) -> dict:
    """Builds the example's body again, at the example's up and ts."""
    if example["run"] is None:
        builder.end_run()
    elif builder.run != example["run"]:
        builder.start_run(example["run"])
    builder._unix_s = lambda up_ms: example["ts"]
    return builder.build(example["k"], body(example), up_ms=round(example["up"] * 1000))


def check(record: dict) -> None:
    """What every generated record has to pass: the Datenspec, nothing extra."""
    parse_record(json.dumps(record), forbid_extra=True)


@pytest.fixture
def clock():
    return Clock(1234)


@pytest.fixture
def builder(clock):
    return RecordBuilder(DEV, FW, 3, now_ms=clock)


# ---------------------------------------------------------------------
# Datenspec examples
# ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "example",
    [ex for kind in PICO_KINDS for ex in examples(kind)],
    ids=lambda ex: "{}-{}".format(ex["k"], ex["seq"]),
)
def test_every_valid_example_rebuilds_into_a_valid_record(example):
    builder = RecordBuilder(example["dev"], example["fw"], example["boot"])
    record = rebuild(builder, example)
    check(record)
    # Everything but seq and v is the example's: seq comes from the builder's
    # own counter, which the next tests check against whole example files,
    # and v is always the firmware's schema version, while the spec's
    # examples of kinds unchanged since v2 keep v: 2, which the spec accepts.
    assert record["v"] == dc.SCHEMA_VERSION
    skipped = ("seq", "v")
    assert {k: v for k, v in record.items() if k not in skipped} == {
        k: v for k, v in example.items() if k not in skipped
    }


@pytest.mark.parametrize("kind", ["data", "run"])
def test_replaying_an_example_file_gives_its_seq(kind):
    """
    data seq restarts at 0 with every run, so an example file that shows a
    later run from its middle (run 10's data starts at seq 3) is replayed
    relative to the first example of each run.
    """
    first = examples(kind)[0]
    builder = RecordBuilder(first["dev"], first["fw"], first["boot"])
    first_seq: dict = {}
    for example in examples(kind):
        record = rebuild(builder, example)
        offset = 0
        if kind == "data":
            offset = first_seq.setdefault(example["run"], example["seq"])
        assert record == {**example, "seq": example["seq"] - offset}


# ---------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------


def test_header_comes_first_and_carries_the_builders_identity(builder):
    record = builder.build("log", {"lvl": "info", "module": "test", "msg": "hi"})
    assert tuple(record)[: len(HEADER)] == HEADER
    assert record["v"] == dc.SCHEMA_VERSION
    assert (record["dev"], record["fw"], record["boot"]) == (DEV, FW, 3)
    check(record)


def test_up_defaults_to_now_and_ts_to_null(builder, clock):
    clock.now = 86_400_123  # a day: needs more than single-precision floats
    record = builder.build("tele", {})
    assert record["up"] == 86400.123
    assert record["ts"] is None


def test_up_ms_is_the_time_of_the_measurement_and_ts_follows_it(clock):
    seen = []
    builder = RecordBuilder(
        DEV, FW, 3, now_ms=clock, unix_s=lambda ms: seen.append(ms) or 1_790_000_000
    )
    clock.now = 50_000
    record = builder.build("tele", {}, up_ms=49_250)
    assert record["up"] == 49.25
    assert record["ts"] == 1_790_000_000
    assert seen == [49_250]  # ts from the same instant, not from now


# ---------------------------------------------------------------------
# seq and run
# ---------------------------------------------------------------------


def test_seq_counts_per_kind(builder):
    kinds = ("tele", "log", "tele", "log", "tele")
    seqs = [(k, builder.build(k, {})["seq"]) for k in kinds]
    assert seqs == [("tele", 0), ("log", 0), ("tele", 1), ("log", 1), ("tele", 2)]


def test_data_seq_restarts_with_every_run_and_the_rest_counts_on(builder):
    builder.start_run(7)
    run7 = [builder.build(k, {})["seq"] for k in ("data", "data", "log", "data")]
    builder.end_run()
    builder.start_run(8)
    run8 = [builder.build(k, {})["seq"] for k in ("data", "log")]
    assert run7 == [0, 1, 0, 2]
    assert run8 == [0, 1]


def test_run_is_null_outside_and_the_end_record_still_belongs_to_the_run(builder):
    assert builder.build("log", {})["run"] is None
    builder.start_run(7)
    assert builder.run == 7
    assert builder.build("run", {})["run"] == 7  # start record
    assert builder.build("run", {})["run"] == 7  # end record, before end_run
    builder.end_run()
    assert builder.run is None
    assert builder.build("log", {})["run"] is None


def test_data_outside_a_run_is_refused_and_uses_no_seq(builder):
    with pytest.raises(ValueError, match="outside a run"):
        builder.build("data", {})
    builder.start_run(1)
    assert builder.build("data", {})["seq"] == 0


def test_body_cannot_set_a_header_field(builder):
    with pytest.raises(ValueError, match="header field seq"):
        builder.build("log", {"seq": 99})


# ---------------------------------------------------------------------
# NaN and infinity
# ---------------------------------------------------------------------


def test_nan_and_infinity_become_null_at_any_depth(builder):
    body = {
        "a": math.nan,
        "b": [1.5, -math.inf, {"c": math.inf}],
        "d": {"e": {"f": math.nan, "g": 2.0}},
        "h": "nan",
        "i": 0,
    }
    record = builder.build("tele", body)
    assert record["a"] is None
    assert record["b"] == [1.5, None, {"c": None}]
    assert record["d"] == {"e": {"f": None, "g": 2.0}}
    assert record["h"] == "nan"  # only floats are touched
    assert record["i"] == 0
    assert "NaN" not in json.dumps(record) and "Infinity" not in json.dumps(record)


def test_a_data_record_with_failed_readings_passes(builder):
    example = examples("data")[0]
    sample = body(example)
    sample["m"]["dht22"]["t"] = math.nan  # a reading the driver got as NaN
    sample["m"]["ds18b20"]["28ff641e8016043c"] = math.inf
    builder.start_run(example["run"])
    record = builder.build("data", sample)
    assert record["m"]["dht22"]["t"] is None
    assert record["m"]["ds18b20"] == {"28ff641e8016043c": None}
    check(record)


# ---------------------------------------------------------------------
# Module-level builder
# ---------------------------------------------------------------------


def test_build_before_init_is_an_error(monkeypatch):
    monkeypatch.setattr(records, "_builder", None)
    with pytest.raises(RuntimeError, match="init"):
        records.build("log", {})


def test_init_sets_the_firmwares_builder(monkeypatch, clock):
    monkeypatch.setattr(records, "_builder", None)
    builder = records.init(DEV, FW, 5, now_ms=clock)
    records.start_run(2)
    record = records.build("data", {})
    records.end_run()
    assert builder.run is None
    assert (record["boot"], record["run"], record["seq"]) == (5, 2, 0)
