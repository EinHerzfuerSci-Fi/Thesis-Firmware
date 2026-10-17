import json
import os
from pathlib import Path

import pytest
import storage as storage_module
from fake_sd import EIO, ENODEV, FailingFile, FakeSdDriver
from storage import CONNECTED, DEGRADED, DISCONNECTED, Storage

REPO_ROOT = Path(__file__).resolve().parent.parent
WIRE_STATES = {"DISCONNECTED", "CONNECTED", "DEGRADED"}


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
    log_dir = Path(card.root) / "log"
    if not log_dir.exists():
        return []
    lines: list[str] = []
    for name in sorted(os.listdir(log_dir)):
        lines.extend((log_dir / name).read_text().splitlines())
    return lines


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
    assert len(store._err_buffer) == 1
    err = store._err_buffer[0]
    assert err["code"] == ENODEV
    assert err["state"] == "DEGRADED"
    assert isinstance(err["state"], str)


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
# Writing and buffering
# ---------------------------------------------------------------------


def test_write_while_connected_lands_on_card(store, card):
    store.mount()
    store._write({"k": "data", "seq": 0})
    store._log_file.flush()
    assert log_lines(card) == ['{"k": "data", "seq": 0}']


def test_write_while_disconnected_is_buffered_not_written(store, card):
    store._write({"k": "data", "seq": 0})
    assert store._buffer == [{"k": "data", "seq": 0}]
    assert log_lines(card) == []


def test_mount_drains_buffer_to_card(store, card):
    store._write({"k": "data", "seq": 0})
    store._write({"k": "data", "seq": 1})
    store.mount()
    assert store._buffer == []
    seqs = [json.loads(line)["seq"] for line in log_lines(card)]
    assert seqs == [0, 1]


def test_write_failure_degrades_and_keeps_record(store, card):
    store.mount()
    store._log_file = FailingFile(store._log_file, fail_write=EIO)
    store._write({"k": "data", "seq": 0})
    assert store.state_name == "DEGRADED"
    assert store._buffer == [{"k": "data", "seq": 0}]
    assert card.unmount_calls == 1
    err = store._err_buffer[-1]
    assert (err["reason"], err["code"], err["state"]) == ("write", EIO, "DEGRADED")


def test_remount_after_degrade_replays_buffer(store, card):
    store.mount()
    store._log_file = FailingFile(store._log_file, fail_write=EIO)
    store._write({"k": "data", "seq": 0})
    assert store.remount() is True
    assert store.state_name == "CONNECTED"
    assert store._buffer == []
    # The err line still has its pre-spec shape until the on_error callback
    # lands, so only the replayed data record is checked here.
    records = [json.loads(line) for line in log_lines(card)]
    assert {"k": "data", "seq": 0} in records
