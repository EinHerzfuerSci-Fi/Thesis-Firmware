import json
import os
from pathlib import Path

import pytest
import storage as storage_module
from fake_sd import EIO, ENODEV, FailingFile, FakeSdDriver
from storage import CONNECTED, DEGRADED, DISCONNECTED, Storage

REPO_ROOT = Path(__file__).resolve().parent.parent
WIRE_STATES = {"DISCONNECTED", "CONNECTED", "DEGRADED"}
EXAMPLES = REPO_ROOT / "Thesis-Datenspec" / "examples" / "valid"


@pytest.fixture
def card(tmp_path, monkeypatch):
    """A fake card rooted in tmp_path, with storage's log dir pointed at it."""
    root = tmp_path / "sd"
    monkeypatch.setattr(storage_module, "LOG_DIR", str(root / "log"))
    return FakeSdDriver(str(root))


@pytest.fixture
def store(card):
    return Storage(driver=card, mount_point=card.root)


def log_lines(card: FakeSdDriver) -> list[str]:
    """Everything on the card as seen by a reader, i.e. only flushed bytes."""
    log_dir = Path(card.root) / "log"
    if not log_dir.exists():
        return []
    lines: list[str] = []
    for name in sorted(os.listdir(log_dir)):
        lines.extend((log_dir / name).read_text().splitlines())
    return lines


def buffered(store: Storage) -> list[dict]:
    return [json.loads(line) for line in store._buffer]


def errors(store: Storage) -> list[dict]:
    return [r for r in buffered(store) if r.get("lvl") == "err"]


# ---------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------


def test_datenspec_const_copy_matches_submodule():
    """The copy on the Pico must never drift from the generated file."""
    copy = REPO_ROOT / "pico" / "datenspec_const.py"
    source = REPO_ROOT / "Thesis-Datenspec" / "pico" / "datenspec_const.py"
    assert copy.read_bytes() == source.read_bytes()


def test_state_names_are_wire_values(store):
    assert store.state == DISCONNECTED
    assert store.state_name == "DISCONNECTED"
    for internal in (DISCONNECTED, CONNECTED, DEGRADED):
        assert storage_module._STATE_NAMES[internal] in WIRE_STATES


# ---------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------


def test_mount_connects_and_opens_first_log(store, card):
    assert store.mount() is True
    assert store.state_name == "CONNECTED"
    assert (Path(card.root) / "log" / "00000.jsonl").exists()


def test_mount_failure_degrades_with_wire_state_in_error(store, card):
    card.fail_mount = ENODEV
    assert store.mount() is False
    assert store.state_name == "DEGRADED"
    [err] = errors(store)
    assert err["code"] == ENODEV
    assert err["state"] == "DEGRADED"


def test_unmount_returns_to_disconnected(store, card):
    store.mount()
    assert store.unmount() is True
    assert store.state_name == "DISCONNECTED"
    assert card.unmount_calls == 1


def test_context_manager_mounts_and_unmounts(card):
    with Storage(driver=card, mount_point=card.root) as s:
        assert s.state == CONNECTED
    assert s.state == DISCONNECTED


# ---------------------------------------------------------------------
# write_record: serialisation
# ---------------------------------------------------------------------


def test_returned_line_is_exactly_what_lands_on_card(store, card):
    store.mount()
    line = store.write_record({"k": "data", "seq": 0}, flush=True)
    assert log_lines(card) == [line]


def test_lines_are_compact(store):
    line = store.write_record({"k": "data", "seq": 0, "m": {"t": 21.5}})
    assert line == '{"k":"data","seq":0,"m":{"t":21.5}}'


def test_record_is_not_mutated(store):
    record = {"k": "data", "seq": 0, "m": {"t": 21.5}}
    snapshot = json.dumps(record)
    store.write_record(record)
    assert json.dumps(record) == snapshot


@pytest.mark.parametrize("kind", ["data", "err", "run", "info", "tele"])
def test_spec_examples_round_trip_unchanged(store, card, kind):
    """A valid Datenspec line goes in and comes out byte for byte."""
    store.mount()
    examples = (EXAMPLES / f"{kind}.jsonl").read_text().splitlines()
    for example in examples:
        store.write_record(json.loads(example))
    store._log_file.flush()
    assert log_lines(card) == examples


def test_unserialisable_record_is_dropped_and_reported(store, card):
    store.mount()
    assert store.write_record({"k": "data", "bad": object()}) is None
    store.write_record({"k": "data", "seq": 1}, flush=True)
    # Nothing partial on the card: the good record is the only line.
    assert log_lines(card) == ['{"k":"data","seq":1}']
    [err] = errors(store)
    assert (err["reason"], err["code"]) == ("serialise", 22)


# ---------------------------------------------------------------------
# write_record: flushing
# ---------------------------------------------------------------------


def test_policy_holds_back_a_single_record(store, card):
    store.mount()
    store.write_record({"k": "data", "seq": 0})
    assert log_lines(card) == []
    assert store._records_since_last_flush == 1


def test_flush_true_reaches_card_immediately(store, card):
    store.mount()
    store.write_record({"k": "data", "seq": 0})
    store.write_record({"k": "run", "seq": 0}, flush=True)
    assert len(log_lines(card)) == 2
    assert store._records_since_last_flush == 0


def test_flush_true_while_disconnected_only_buffers(store, card):
    line = store.write_record({"k": "run", "seq": 0}, flush=True)
    assert line is not None
    assert store._buffer == [line]


# ---------------------------------------------------------------------
# Degrading and buffering
# ---------------------------------------------------------------------


def test_write_while_disconnected_is_buffered_not_written(store, card):
    line = store.write_record({"k": "data", "seq": 0})
    assert store._buffer == [line]
    assert log_lines(card) == []


def test_mount_drains_buffer_to_card(store, card):
    store.write_record({"k": "data", "seq": 0})
    store.write_record({"k": "data", "seq": 1})
    store.mount()
    assert store._buffer == []
    seqs = [json.loads(line)["seq"] for line in log_lines(card)]
    assert seqs == [0, 1]


def test_write_failure_degrades_and_keeps_line(store, card):
    store.mount()
    store._log_file = FailingFile(store._log_file, fail_write=EIO)
    line = store.write_record({"k": "data", "seq": 0})
    assert store.state_name == "DEGRADED"
    # The error is detected while writing, so it is buffered just before
    # the line that triggered it.
    assert store._buffer[-1] == line
    assert card.unmount_calls == 1
    err = errors(store)[-1]
    assert (err["reason"], err["code"], err["state"]) == ("write", EIO, "DEGRADED")


def test_flush_failure_on_forced_flush_degrades(store, card):
    store.mount()
    store._log_file = FailingFile(store._log_file, fail_flush=EIO)
    line = store.write_record({"k": "run", "seq": 0}, flush=True)
    assert store.state_name == "DEGRADED"
    assert errors(store)[-1]["reason"] == "flush"
    # Written but never flushed: kept for the replay. A duplicate line after
    # the remount is allowed, the pipeline deduplicates by (dev, boot, k, seq).
    assert store._buffer[-1] == line


def test_remount_after_degrade_replays_buffer(store, card):
    store.mount()
    store._log_file = FailingFile(store._log_file, fail_write=EIO)
    line = store.write_record({"k": "data", "seq": 0})
    assert store.remount() is True
    assert store.state_name == "CONNECTED"
    assert store._buffer == []
    assert line in log_lines(card)


# ---------------------------------------------------------------------
# Bounded, ordered buffer
# ---------------------------------------------------------------------


def small_store(card, cap=1000, max_bytes=1_000_000) -> Storage:
    return Storage(
        driver=card, mount_point=card.root, buffer_cap=cap, buffer_bytes=max_bytes
    )


def assert_buffer_invariants(store: Storage) -> None:
    assert store.buffer_fill <= store.buffer_cap
    assert store._buffer_bytes == sum(len(line) for line in store._buffer)


def test_fill_never_exceeds_cap(card):
    store = small_store(card, cap=3)
    for seq in range(10):
        store.write_record({"k": "data", "seq": seq})
        assert_buffer_invariants(store)
    assert store.buffer_fill == 3
    assert store.buffer_cap == 3


def test_overflow_drops_oldest_and_keeps_newest(card):
    store = small_store(card, cap=4)
    for seq in range(10):
        store.write_record({"k": "data", "seq": seq})
    seqs = [r["seq"] for r in buffered(store) if r.get("k") == "data"]
    assert seqs == sorted(seqs)
    assert seqs[-1] == 9
    assert store.dropped == 10 - 4


def test_byte_bound_drops_before_record_bound(card):
    store = small_store(card, cap=1000, max_bytes=200)
    for seq in range(20):
        store.write_record({"k": "data", "seq": seq, "pad": "x" * 30})
        assert store._buffer_bytes <= 200
        assert_buffer_invariants(store)
    assert store.buffer_fill < 20
    assert store.dropped > 0


def test_a_line_larger_than_the_byte_bound_is_still_kept(card):
    store = small_store(card, max_bytes=10)
    line = store.write_record({"k": "data", "seq": 0, "pad": "x" * 50})
    assert store._buffer == [line]


def test_overflow_is_reported_once_when_the_card_returns(card):
    store = small_store(card, cap=5)
    for seq in range(50):
        store.write_record({"k": "data", "seq": seq})
    # Nothing in RAM says so yet: a buffered report would be dropped too.
    assert errors(store) == []
    assert store.dropped == 45

    store.mount()
    first, *rest = map(json.loads, log_lines(card))
    assert first["reason"] == "buffer_overflow: 45 lines dropped"
    assert first["code"] == 12
    assert [r["seq"] for r in rest] == [45, 46, 47, 48, 49]


def test_each_outage_reports_its_own_drops(card):
    store = small_store(card, cap=2)
    for seq in range(5):
        store.write_record({"k": "data", "seq": seq})
    store.mount()
    store.unmount()
    for seq in range(5, 8):
        store.write_record({"k": "data", "seq": seq})
    store.mount()
    reports = [
        r["reason"]
        for r in map(json.loads, log_lines(card))
        if r.get("lvl") == "err"
    ]
    assert reports == [
        "buffer_overflow: 3 lines dropped",
        "buffer_overflow: 1 lines dropped",
    ]
    assert store.dropped == 4


def test_no_overflow_means_no_report(store, card):
    store.write_record({"k": "data", "seq": 0})
    store.mount()
    assert [json.loads(line)["k"] for line in log_lines(card)] == ["data"]


def test_errors_and_data_replay_in_arrival_order(store, card):
    store.mount()
    store.write_record({"k": "data", "seq": 0}, flush=True)
    store._log_file = FailingFile(store._log_file, fail_write=EIO)
    store.write_record({"k": "data", "seq": 1})  # degrades
    store.write_record({"k": "data", "seq": 2})
    store.mount()
    order = [
        r.get("seq") if r.get("k") == "data" else r["reason"]
        for r in map(json.loads, log_lines(card))
    ]
    assert order == [0, "write", 1, 2]


def test_drain_empties_buffer_and_byte_count(store, card):
    store.write_record({"k": "data", "seq": 0})
    store.mount()
    assert store.buffer_fill == 0
    assert store._buffer_bytes == 0


def test_failed_drain_keeps_the_drop_count_for_the_next_one(card):
    store = small_store(card, cap=2)
    store.mount()
    for seq in range(4):
        store._buffer_line(json.dumps({"k": "data", "seq": seq}))
    store._log_file = FailingFile(store._log_file, fail_write=EIO)
    assert store._drain_buffers() is False
    # 2 from the overflow, 1 pushed out by the drain error itself.
    assert store._dropped_since_drain == 3

    assert store.mount() is True
    reports = [
        r["reason"]
        for r in map(json.loads, log_lines(card))
        if r.get("reason", "").startswith("buffer_overflow")
    ]
    assert reports == ["buffer_overflow: 3 lines dropped"]
