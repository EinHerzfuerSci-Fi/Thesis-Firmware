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


def errors(store: Storage) -> list[dict]:
    return [json.loads(line) for line in store._err_buffer]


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
    assert store._buffer == [line]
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
    assert store._buffer == [line]


def test_remount_after_degrade_replays_buffer(store, card):
    store.mount()
    store._log_file = FailingFile(store._log_file, fail_write=EIO)
    line = store.write_record({"k": "data", "seq": 0})
    assert store.remount() is True
    assert store.state_name == "CONNECTED"
    assert store._buffer == []
    assert line in log_lines(card)
