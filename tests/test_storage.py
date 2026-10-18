import json
import os
from pathlib import Path

import pytest
import storage as storage_module
from datenspec.models import parse_record
from fake_sd import (
    EACCES,
    EBUSY,
    EIO,
    EMFILE,
    ENODEV,
    ENOSPC,
    FailingFile,
    FakeFlash,
    FakeSdDriver,
)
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


@pytest.fixture(autouse=True)
def flash(tmp_path, monkeypatch):
    """
    The flash buffer in tmp_path, for every test.

    Autouse so that no test, whatever Storage it builds, writes to the
    real /buf_a.jsonl of the machine running the tests.
    """
    fake = FakeFlash(str(tmp_path / "flash"))
    fake.install(monkeypatch, storage_module)
    return fake


class ErrorSink:
    """
    Stands in for the record builder that receives Storage's errors.

    Builds the err record the way the real receiver will: the header from
    the spec's own example, the body from the callback, and hands it back
    through write_record with flush, as the Storage docstring asks.
    """

    def __init__(self):
        self.calls: list[tuple] = []
        self.store: Storage | None = None
        self._seq = 0

    def __call__(self, module, reason, code, state):
        self.calls.append((module, reason, code, state))
        if self.store is None:
            return
        record = dict(ERR_HEADER, seq=self._seq)
        record.update(module=module, reason=reason, code=code, state=state)
        self._seq += 1
        self.store.write_record(record, flush=True)

    @property
    def reasons(self) -> list[str]:
        return [call[1] for call in self.calls]


ERR_EXAMPLE = json.loads((EXAMPLES / "err.jsonl").read_text().splitlines()[0])
ERR_HEADER = {
    key: ERR_EXAMPLE[key]
    for key in ("v", "k", "dev", "fw", "boot", "run", "seq", "up", "ts")
}


@pytest.fixture
def sink():
    return ErrorSink()


def make_store(card, sink, **kwargs) -> Storage:
    # Flash off unless a test asks for it: most tests here are about the RAM
    # buffer, which is what Storage falls back to when flash fails. The flash
    # tier has its own tests below and its own fixture, flash_store.
    kwargs.setdefault("flash_bytes", 0)
    store = Storage(driver=card, mount_point=card.root, on_error=sink, **kwargs)
    sink.store = store
    return store


@pytest.fixture
def store(card, sink):
    return make_store(card, sink)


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


def err_records(lines: list[str]) -> list[dict]:
    return [r for r in map(json.loads, lines) if r.get("k") == "err"]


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


def test_mount_failure_degrades_with_wire_state_in_error(store, card, sink):
    card.fail_mount = ENODEV
    assert store.mount() is False
    assert store.state_name == "DEGRADED"
    assert sink.calls == [("storage", "mounting", ENODEV, "DEGRADED")]
    # The receiver's record waits in the buffer for the card.
    [err] = err_records(store._buffer)
    assert err["code"] == ENODEV


def test_unmount_returns_to_disconnected(store, card):
    store.mount()
    assert store.unmount() is True
    assert store.state_name == "DISCONNECTED"
    assert card.unmount_calls == 1


def test_context_manager_mounts_and_unmounts(card):
    with Storage(driver=card, mount_point=card.root, on_error=ErrorSink()) as s:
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


def test_unserialisable_record_is_dropped_and_reported(store, card, sink):
    store.mount()
    assert store.write_record({"k": "data", "bad": object()}) is None
    store.write_record({"k": "data", "seq": 1}, flush=True)
    assert sink.calls == [("storage", "serialise", 22, "CONNECTED")]
    # Nothing partial on the card: the err record, then the good record.
    lines = log_lines(card)
    assert [json.loads(line)["k"] for line in lines] == ["err", "data"]
    assert lines[1] == '{"k":"data","seq":1}'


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


def test_write_failure_degrades_and_keeps_line(store, card, sink):
    store.mount()
    store._log_file = FailingFile(store._log_file, fail_write=EIO)
    line = store.write_record({"k": "data", "seq": 0})
    assert store.state_name == "DEGRADED"
    # The error is detected while writing, so it is buffered just before
    # the line that triggered it.
    assert store._buffer[-1] == line
    assert card.unmount_calls == 1
    assert sink.calls == [("storage", "write", EIO, "DEGRADED")]


def test_flush_failure_on_forced_flush_degrades(store, card, sink):
    store.mount()
    store._log_file = FailingFile(store._log_file, fail_flush=EIO)
    line = store.write_record({"k": "run", "seq": 0}, flush=True)
    assert store.state_name == "DEGRADED"
    assert sink.reasons == ["flush"]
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


def test_reconnect_waits_out_the_backoff_and_doubles_it(store, card, ticks):
    card.fail_mount = ENODEV
    store.mount()
    assert store.state == DEGRADED
    assert card.mount_calls == 1

    ticks.advance(9_999)
    assert store.reconnect() is False
    assert card.mount_calls == 1  # not due yet

    ticks.advance(1)
    assert store.reconnect() is False
    assert card.mount_calls == 2  # first retry after 10 s

    ticks.advance(19_999)
    store.reconnect()
    assert card.mount_calls == 2  # the next one after 20 s
    ticks.advance(1)
    store.reconnect()
    assert card.mount_calls == 3


def test_reconnect_delay_is_capped(store, card, ticks):
    card.fail_mount = ENODEV
    store.mount()
    for _ in range(10):
        ticks.advance(300_000)
        store.reconnect()
    calls = card.mount_calls
    ticks.advance(299_999)
    store.reconnect()
    assert card.mount_calls == calls
    ticks.advance(1)
    store.reconnect()
    assert card.mount_calls == calls + 1


def test_reconnect_brings_the_card_back_and_replays(store, card, sink, ticks):
    card.fail_mount = ENODEV
    store.mount()
    line = store.write_record({"k": "data", "seq": 0})
    card.fail_mount = None  # card pushed back in
    ticks.advance(10_000)
    assert store.reconnect() is True
    assert store.state_name == "CONNECTED"
    assert line in log_lines(card)
    # A card that stayed out across attempts was reported once.
    assert sink.reasons.count("mounting") == 1


def test_reconnect_after_a_new_outage_starts_at_the_shortest_delay(
    store, card, ticks
):
    card.fail_mount = ENODEV
    store.mount()
    for _ in range(4):  # backoff up to 160 s
        ticks.advance(300_000)
        store.reconnect()
    card.fail_mount = None
    ticks.advance(300_000)
    assert store.reconnect() is True

    store._log_file = FailingFile(store._log_file, fail_write=EIO)
    store.write_record({"k": "data", "seq": 1})
    assert store.state == DEGRADED
    calls = card.mount_calls
    ticks.advance(10_000)
    store.reconnect()
    assert card.mount_calls == calls + 1


def test_reconnect_leaves_a_deliberate_unmount_alone(store, card, ticks):
    store.mount()
    store.unmount()
    ticks.advance(1_000_000)
    assert store.reconnect() is False
    assert store.state == DISCONNECTED
    assert card.mount_calls == 1


def test_reconnect_when_connected_does_nothing(store, card):
    store.mount()
    assert store.reconnect() is True
    assert card.mount_calls == 1


# ---------------------------------------------------------------------
# Bounded, ordered buffer
# ---------------------------------------------------------------------


def small_store(card, cap=1000, max_bytes=1_000_000, sink=None) -> Storage:
    return make_store(
        card, sink or ErrorSink(), buffer_cap=cap, buffer_bytes=max_bytes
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
    # Nothing reported yet: a buffered report would be dropped too.
    assert err_records(store._buffer) == []
    assert store.dropped == 45

    store.mount()
    first, *rest = map(json.loads, log_lines(card))
    assert first["k"] == "err"
    assert first["module"] == "storage"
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
        if r.get("k") == "err"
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


def test_failed_drain_reports_add_up_to_dropped(card):
    sink = ErrorSink()
    store = small_store(card, cap=2, sink=sink)
    store.mount()
    for seq in range(4):
        store._buffer_line(json.dumps({"k": "data", "seq": seq}))
    store._log_file = FailingFile(store._log_file, fail_write=EIO)

    # The overflow report is the first write and takes the card away.
    assert store._drain_buffers() is False
    assert store.state_name == "DEGRADED"
    # The write error inside the receiver is not reported: no err about err.
    assert sink.reasons == ["buffer_overflow: 2 lines dropped"]
    assert store.errors_suppressed == 1

    assert store.mount() is True
    reports = [
        r["reason"]
        for r in err_records(log_lines(card))
        if r["reason"].startswith("buffer_overflow")
    ]
    # Written first: the line the buffered report pushed out. Then the
    # replay, which carries the report that missed the card the first time.
    assert reports == [
        "buffer_overflow: 1 lines dropped",
        "buffer_overflow: 2 lines dropped",
    ]
    assert sum(int(r.split()[1]) for r in reports) == store.dropped == 3


# ---------------------------------------------------------------------
# on_error
# ---------------------------------------------------------------------


def test_err_record_has_the_spec_fields(store, card):
    store.mount()
    store.write_record({"k": "data", "bad": object()})
    [err] = err_records(log_lines(card))
    assert err.keys() == ERR_EXAMPLE.keys()
    assert err["module"] == "storage"
    assert err["state"] in WIRE_STATES


def test_identical_errors_are_reported_once_per_run(store, card, sink):
    card.fail_mount = ENODEV
    for _ in range(5):
        store.mount()
    assert sink.reasons == ["mounting"]

    card.fail_mount = None
    store.mount()  # success starts a new run
    store.unmount()
    card.fail_mount = ENODEV
    store.mount()
    assert sink.reasons == ["mounting", "mounting"]


def test_error_while_writing_an_err_record_is_suppressed(store, card, sink):
    store.mount()
    store._log_file = FailingFile(store._log_file, fail_write=EIO)
    store.write_record({"k": "data", "bad": object()})
    assert sink.reasons == ["serialise"]
    assert store.errors_suppressed == 1
    assert store.state_name == "DEGRADED"
    # The err record itself is not lost, it waits for the card.
    [err] = err_records(store._buffer)
    assert err["reason"] == "serialise"


def test_a_failing_receiver_does_not_break_storage(card, capsys):
    def broken(*args):
        raise RuntimeError("builder bug")

    store = Storage(
        driver=card, mount_point=card.root, on_error=broken, flash_bytes=0
    )
    store.mount()
    store._log_file = FailingFile(store._log_file, fail_write=EIO)
    line = store.write_record({"k": "data", "seq": 0})
    assert store.state_name == "DEGRADED"
    assert store._buffer == [line]
    assert "builder bug" in capsys.readouterr().out


def test_unmount_reports_after_releasing_the_card(store, card, sink):
    store.mount()
    store._log_file = FailingFile(store._log_file, fail_flush=EIO)
    assert store.unmount() is False
    assert store.state_name == "DISCONNECTED"
    assert card.unmount_calls == 1
    assert sink.calls == [("storage", "unmount_flush", EIO, "DISCONNECTED")]
    [err] = err_records(store._buffer)
    assert err["reason"] == "unmount_flush"


def test_default_receiver_prints(card, capsys):
    card.fail_mount = ENODEV
    store = Storage(driver=card, mount_point=card.root)
    store.mount()
    assert f"err storage mounting {ENODEV} DEGRADED" in capsys.readouterr().out
    assert store._buffer == []


# ---------------------------------------------------------------------
# File level
# ---------------------------------------------------------------------


def log_files(card: FakeSdDriver) -> list[str]:
    return sorted(os.listdir(Path(card.root) / "log"))


def fail_append_opens(monkeypatch, errno_code=EIO):
    """Makes storage's open() fail for the log, like a card that went away."""
    real_open = open

    def failing_open(path, mode="r", *args, **kwargs):
        if "a" in mode:
            raise OSError(errno_code, os.strerror(errno_code))
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(storage_module, "open", failing_open, raising=False)


def test_mount_from_degraded_that_fails_to_open_releases_the_card(
    store, card, monkeypatch
):
    card.fail_mount = ENODEV
    store.mount()
    assert store.state_name == "DEGRADED"

    card.fail_mount = None
    fail_append_opens(monkeypatch)
    assert store.mount() is False  # card mounted, log not opened
    assert card.mounted is False  # ...and the card was let go again

    monkeypatch.undo()
    monkeypatch.setattr(storage_module, "LOG_DIR", str(Path(card.root) / "log"))
    assert store.mount() is True  # no EPERM from a leaked mount


def test_rotation_splits_at_the_limit_without_splitting_records(
    store, card, monkeypatch
):
    monkeypatch.setattr(storage_module, "LOG_ROTATE_BYTES", 100)
    store.mount()
    lines = [store.write_record({"k": "data", "seq": seq}) for seq in range(20)]
    store._flush()

    names = log_files(card)
    assert names == [f"{i:05d}.jsonl" for i in range(len(names))]
    assert len(names) > 1
    for name in names[:-1]:
        size = (Path(card.root) / "log" / name).stat().st_size
        assert 100 <= size < 100 + max(len(line) + 1 for line in lines)
    assert log_lines(card) == lines  # every record whole, in order


def test_drain_rotates_too(card, monkeypatch):
    monkeypatch.setattr(storage_module, "LOG_ROTATE_BYTES", 100)
    store = small_store(card)
    lines = [store.write_record({"k": "data", "seq": seq}) for seq in range(20)]
    store.mount()
    assert len(log_files(card)) > 1
    assert log_lines(card) == lines


def test_remount_continues_the_newest_file_below_the_limit(store, card):
    store.mount()
    store.write_record({"k": "data", "seq": 0})
    store.unmount()
    store.mount()
    store.write_record({"k": "data", "seq": 1}, flush=True)
    assert log_files(card) == ["00000.jsonl"]
    assert [json.loads(line)["seq"] for line in log_lines(card)] == [0, 1]


def test_failed_rotation_degrades_and_loses_nothing(store, card, sink, monkeypatch):
    monkeypatch.setattr(storage_module, "LOG_ROTATE_BYTES", 30)
    store.mount()
    fail_append_opens(monkeypatch)
    line = store.write_record({"k": "data", "seq": 0, "pad": "x" * 20})
    assert store.state_name == "DEGRADED"
    assert sink.reasons == ["rotate"]
    # Flushed into the old file before the new one was opened.
    assert log_lines(card) == [line]


def write_log(card: FakeSdDriver, content: str) -> Path:
    path = Path(card.root) / "log" / "00000.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(content)
    return path


def test_unfinished_last_line_is_closed_before_appending(store, card, sink):
    write_log(card, '{"k":"data","seq":0}\n{"k":"data","se')
    store.mount()
    line = store.write_record({"k": "data", "seq": 1}, flush=True)

    lines = log_lines(card)
    assert lines[0] == '{"k":"data","seq":0}'
    assert lines[1] == '{"k":"data","se'  # kept, but on its own
    assert json.loads(lines[2])["reason"] == "repaired unfinished last line"
    assert lines[3] == line
    assert sink.calls == [("storage", "repaired unfinished last line", 0, "CONNECTED")]


def test_complete_last_line_is_left_alone(store, card, sink):
    write_log(card, '{"k":"data","seq":0}\n')
    store.mount()
    store.write_record({"k": "data", "seq": 1}, flush=True)
    assert [json.loads(line)["seq"] for line in log_lines(card)] == [0, 1]
    assert sink.calls == []


def test_existing_file_size_counts_toward_rotation(store, card, monkeypatch):
    monkeypatch.setattr(storage_module, "LOG_ROTATE_BYTES", 50)
    write_log(card, '{"k":"data","seq":0,"pad":"' + "x" * 20 + '"}\n')
    store.mount()
    store.write_record({"k": "data", "seq": 1})
    assert log_files(card) == ["00000.jsonl", "00001.jsonl"]


# ---------------------------------------------------------------------
# Flush timer
# ---------------------------------------------------------------------

# Offline policy (uplink_status False): 4 records or 30 s.
OFFLINE_SECONDS = 30


def test_time_bound_flushes_after_the_offline_interval(store, card, ticks):
    store.mount()
    store.write_record({"k": "data", "seq": 0})
    ticks.advance(OFFLINE_SECONDS * 1000 - 1)
    store.write_record({"k": "data", "seq": 1})
    assert log_lines(card) == []  # 2 records, 29.999 s: not due

    ticks.advance(1)
    store.write_record({"k": "data", "seq": 2})
    assert len(log_lines(card)) == 3


def test_time_bound_survives_the_tick_wrap(store, card, ticks):
    ticks.now = ticks.PERIOD - 1000  # one second before ticks_ms wraps
    store.mount()
    store.write_record({"k": "data", "seq": 0}, flush=True)
    ticks.advance(OFFLINE_SECONDS * 1000)
    assert ticks.ticks_ms() < 1000 * OFFLINE_SECONDS  # it did wrap
    store.write_record({"k": "data", "seq": 1})
    assert len(log_lines(card)) == 2


def test_wall_clock_jump_does_not_fire_the_time_bound(card, sink, monkeypatch):
    # Before NTP the Pico's wall clock counts from its 2000 epoch.
    wall = {"now": 5}
    monkeypatch.setattr(storage_module.time, "time", lambda: wall["now"])
    store = make_store(card, sink)
    store.mount()
    store.write_record({"k": "data", "seq": 0})
    wall["now"] = 1_792_000_000  # first NTP sync: a leap of 56 years
    store.write_record({"k": "data", "seq": 1})
    assert log_lines(card) == []


def test_record_bound_still_flushes_with_a_frozen_clock(store, card):
    store.mount()
    for seq in range(4):
        store.write_record({"k": "data", "seq": seq})
    assert len(log_lines(card)) == 4


# ---------------------------------------------------------------------
# Status surface for tele and info
# ---------------------------------------------------------------------


def spec_example(kind: str, index: int = 0) -> dict:
    return json.loads((EXAMPLES / f"{kind}.jsonl").read_text().splitlines()[index])


class StatVfs(tuple):
    """os.statvfs result as MicroPython returns it: a plain 10-tuple."""

    def __new__(cls, frsize, blocks, bfree):
        # bsize, frsize, blocks, bfree, bavail, files, ffree, favail, flag, namemax
        fields = (frsize, frsize, blocks, bfree, bfree, 0, 0, 0, 0, 255)
        return super().__new__(cls, fields)


def fake_statvfs(monkeypatch, result=None, error=None):
    def statvfs(path):
        if error is not None:
            raise OSError(error, os.strerror(error))
        return result

    monkeypatch.setattr(storage_module.os, "statvfs", statvfs)


def test_groups_have_the_spec_shape(store):
    store.mount()
    tele = spec_example("tele")
    assert store.tele_sd().keys() == tele["sd"].keys()
    assert store.tele_buf().keys() == tele["buf"].keys()
    assert store.info_sd().keys() == spec_example("info")["sd"].keys()


def test_tele_groups_follow_state_and_buffer(card):
    store = small_store(card, cap=3)
    assert store.tele_sd() == {"state": "DISCONNECTED"}
    for seq in range(5):
        store.write_record({"k": "data", "seq": seq})
    assert store.tele_buf() == {"fill": 3, "cap": 3}
    store.mount()
    assert store.tele_sd() == {"state": "CONNECTED"}
    assert store.tele_buf() == {"fill": 0, "cap": 3}


def test_capacity_is_bytes_from_statvfs(store, monkeypatch):
    store.mount()
    # A 32 GB card with 32 KiB clusters: beyond MicroPython's small ints.
    fake_statvfs(monkeypatch, StatVfs(32768, 976_562, 946_044))
    assert store.capacity() == (32768 * 976_562, 32768 * 946_044)
    assert store.info_sd() == {"total": 32768 * 976_562, "free": 32768 * 946_044}
    assert store.info_sd()["total"] > 2**30  # a long int on the Pico


def test_capacity_of_the_real_test_filesystem_is_sane(store):
    store.mount()
    total, free = store.capacity()
    assert isinstance(total, int) and isinstance(free, int)
    assert 0 <= free <= total


def test_free_never_exceeds_total(store, monkeypatch):
    store.mount()
    fake_statvfs(monkeypatch, StatVfs(512, 100, 120))  # a confused driver
    assert store.capacity() == (51_200, 51_200)


@pytest.mark.parametrize("fail_mount", [None, ENODEV])
def test_no_card_means_info_sd_null(store, card, fail_mount):
    card.fail_mount = fail_mount
    if fail_mount:
        store.mount()  # DEGRADED
    assert store.capacity() is None
    assert store.info_sd() is None


def test_statvfs_failure_degrades(store, card, sink, monkeypatch):
    store.mount()
    fake_statvfs(monkeypatch, error=EIO)
    assert store.info_sd() is None
    assert store.state_name == "DEGRADED"
    assert sink.calls == [("storage", "statvfs", EIO, "DEGRADED")]
    assert card.mounted is False


# ---------------------------------------------------------------------
# Flash buffer
# ---------------------------------------------------------------------

# Halves of 100 bytes: a {"k":"data","seq":N} line is 21 or 22 bytes with
# its newline, so a half takes five lines before the next one switches.
SMALL_FLASH = 200
HALF = SMALL_FLASH // 2


def flash_store(card, sink=None, flash_bytes=100_000, **kwargs) -> Storage:
    return make_store(card, sink or ErrorSink(), flash_bytes=flash_bytes, **kwargs)


def data(seq: int) -> dict:
    return {"k": "data", "seq": seq}


def seqs_of(lines: list[str]) -> list[int]:
    return [json.loads(line)["seq"] for line in lines if kind_of(line) == "data"]


def arrival_order(lines: list[str]) -> list:
    """Data records as their seq, err records as their reason."""
    return [
        r["seq"] if r["k"] == "data" else r["reason"] for r in map(json.loads, lines)
    ]


def test_default_storage_buffers_in_flash(card, flash):
    import config

    store = Storage(driver=card, mount_point=card.root, on_error=ErrorSink())
    assert store._flash_cap == config.LOG_FLASH_BUFFER_BYTES == 128_000
    line = store.write_record(data(0))
    assert flash.lines(0) == [line]
    assert store._buffer == []


def test_lines_go_to_flash_not_ram_while_the_card_is_missing(card, flash):
    store = flash_store(card)
    lines = [store.write_record(data(seq)) for seq in range(3)]
    assert flash.lines(0) == lines
    assert not flash.exists(1)
    assert store._buffer == []
    assert store.flash_buffer_bytes == sum(len(line) + 1 for line in lines)
    assert log_lines(card) == []


def test_flash_is_untouched_while_connected(card, flash):
    store = flash_store(card)
    store.mount()
    for seq in range(5):
        store.write_record(data(seq))
    assert flash.writes == 0
    assert not flash.exists(0) and not flash.exists(1)


def test_tele_buf_reports_only_the_ram_buffer(card, flash):
    store = flash_store(card, buffer_cap=3)
    for seq in range(5):
        store.write_record(data(seq))
    assert store.flash_buffer_bytes > 0
    assert store.tele_buf() == {"fill": 0, "cap": 3}

    flash.fail_write = EIO
    store.write_record(data(5))
    # The flash_write err record and the line, both in RAM now.
    assert store.tele_buf() == {"fill": 2, "cap": 3}


def test_mount_drains_flash_in_order_and_deletes_the_halves(card, flash):
    store = flash_store(card)
    lines = [store.write_record(data(seq)) for seq in range(5)]
    assert store.mount() is True
    assert log_lines(card) == lines
    assert not flash.exists(0) and not flash.exists(1)
    assert store.flash_buffer_bytes == 0


def test_a_full_half_switches_and_never_leaves_two_full_halves(card, flash):
    store = flash_store(card, flash_bytes=SMALL_FLASH)
    lines = []
    for seq in range(40):
        lines.append(store.write_record(data(seq)))
        assert not (flash.size(0) >= HALF and flash.size(1) >= HALF)
        assert store.flash_buffer_bytes == flash.size(0) + flash.size(1)
        assert store.flash_buffer_bytes < SMALL_FLASH + 22
    assert store.dropped > 0
    # What is left is the newest lines, without a gap.
    kept = flash.lines(0) + flash.lines(1)
    assert sorted(seqs_of(kept)) == list(range(40 - len(kept), 40))
    assert len(kept) + store.dropped == 40


def test_older_half_drains_first_and_drops_are_reported(card, flash):
    store = flash_store(card, flash_bytes=SMALL_FLASH)
    lines = [store.write_record(data(seq)) for seq in range(12)]
    # 0-4 filled a, 5-9 filled b and pushed a out, 10-11 went to a again:
    # the older half is b.
    assert flash.lines(1) == lines[5:10]
    assert flash.lines(0) == lines[10:]

    store.mount()
    first, *rest = log_lines(card)
    assert json.loads(first)["reason"] == "buffer_overflow: 5 lines dropped"
    assert json.loads(first)["code"] == 12
    assert rest == lines[5:]
    assert store.dropped == 5


def test_flash_and_ram_drops_add_up_in_one_report(card, flash, sink):
    store = flash_store(card, sink, flash_bytes=SMALL_FLASH, buffer_cap=2)
    for seq in range(12):  # 5 dropped from flash
        store.write_record(data(seq))
    flash.fail_write = EIO
    for seq in range(12, 16):  # err record + 4 lines into a RAM of 2
        store.write_record(data(seq))
    assert store.dropped == 5 + 3

    store.mount()
    reports = [
        r["reason"]
        for r in err_records(log_lines(card))
        if r["reason"].startswith("buffer_overflow")
    ]
    assert reports == ["buffer_overflow: 8 lines dropped"]
    assert seqs_of(log_lines(card)) == list(range(5, 12)) + [14, 15]


def test_flash_survives_a_reboot_and_drains_at_the_first_mount(card, flash):
    before = flash_store(card, flash_bytes=SMALL_FLASH)
    lines = [before.write_record(data(seq)) for seq in range(12)]

    after = flash_store(card, flash_bytes=SMALL_FLASH)  # the next boot
    assert after.flash_buffer_bytes == before.flash_buffer_bytes
    assert after.mount() is True
    # Older half first. The drops happened in the previous boot, whose
    # counter is gone with it, so there is no report.
    assert log_lines(card) == lines[5:]
    assert not flash.exists(0) and not flash.exists(1)


def test_after_a_reboot_appending_continues_in_the_newer_half(card, flash):
    before = flash_store(card, flash_bytes=SMALL_FLASH)
    lines = [before.write_record(data(seq)) for seq in range(12)]

    after = flash_store(card, flash_bytes=SMALL_FLASH)
    more = [after.write_record(data(seq)) for seq in range(12, 14)]
    # b is full, so a is current. Taking b as current would switch at once
    # and push out a, the newer half.
    assert flash.lines(1) == lines[5:10]
    assert flash.lines(0) == lines[10:] + more


@pytest.mark.parametrize("index", [0, 1])
def test_after_a_reboot_a_partly_filled_half_is_continued(card, flash, index):
    Path(flash.paths[index]).write_text('{"k":"data","seq":0}\n')
    store = flash_store(card, flash_bytes=SMALL_FLASH)
    line = store.write_record(data(1))
    assert flash.lines(index) == ['{"k":"data","seq":0}', line]
    assert not flash.exists(1 - index)


def test_a_torn_flash_append_is_closed_after_a_reboot(card, flash):
    before = flash_store(card)
    first = before.write_record(data(0))
    flash.torn_write = True
    before.write_record(data(1))  # reset in the middle of this append
    flash.torn_write = False

    sink = ErrorSink()
    after = flash_store(card, sink)
    line = after.write_record(data(2))
    assert sink.calls == [
        ("storage", "repaired unfinished flash line", 0, "DISCONNECTED")
    ]
    after.mount()
    first_on_card, fragment, report, last = log_lines(card)
    assert first_on_card == first
    assert kind_of(fragment) is None  # on its own, for readers to skip
    assert json.loads(report)["reason"] == "repaired unfinished flash line"
    assert last == line


def test_flash_write_failure_falls_back_to_ram_in_arrival_order(card, flash, sink):
    store = flash_store(card, sink)
    store.write_record(data(0))
    flash.fail_write = ENOSPC
    store.write_record(data(1))
    flash.fail_write = None  # flash would work again...
    store.write_record(data(2))
    assert sink.calls == [("storage", "flash_write", ENOSPC, "DISCONNECTED")]
    assert seqs_of(flash.lines(0)) == [0]
    # ...but RAM keeps taking lines until the drain, so it only ever holds
    # lines newer than all of flash.
    assert seqs_of(store._buffer) == [1, 2]

    store.mount()
    assert arrival_order(log_lines(card)) == [0, "flash_write", 1, 2]
    assert not flash.exists(0)

    store.unmount()  # the next outage uses flash again
    line = store.write_record(data(3))
    assert flash.lines(0) == [line]
    assert store._buffer == []


def test_flash_that_cannot_be_opened_falls_back_to_ram(card, flash, sink):
    flash.fail_open = EIO
    store = flash_store(card, sink)
    line = store.write_record(data(0))
    assert sink.calls == [("storage", "flash_load", EIO, "DISCONNECTED")]
    assert store._buffer[-1] == line

    flash.fail_open = None
    store.mount()
    assert arrival_order(log_lines(card)) == ["flash_load", 0]


def test_failed_switch_keeps_both_halves_and_falls_back_to_ram(card, flash, sink):
    store = flash_store(card, sink, flash_bytes=SMALL_FLASH)
    lines = [store.write_record(data(seq)) for seq in range(9)]
    flash.fail_remove = EIO
    line = store.write_record(data(9))  # needs a pushed out
    assert sink.reasons == ["flash_switch"]
    assert flash.lines(0) + flash.lines(1) == lines
    assert store._buffer[-1] == line
    assert store.dropped == 0

    flash.fail_remove = None
    store.mount()
    assert arrival_order(log_lines(card)) == list(range(9)) + ["flash_switch", 9]


def test_flash_read_failure_keeps_the_halves_for_the_next_drain(card, flash, sink):
    store = flash_store(card, sink)
    lines = [store.write_record(data(seq)) for seq in range(3)]
    flash.fail_read = EIO
    assert store.mount() is True
    assert store.state_name == "CONNECTED"  # the card is fine
    assert sink.calls == [("storage", "flash_read", EIO, "CONNECTED")]
    assert flash.lines(0) == lines

    flash.fail_read = None
    store.remount()
    assert arrival_order(log_lines(card)) == ["flash_read", 0, 1, 2]
    assert not flash.exists(0)


def test_failed_clear_replays_the_halves_again(card, flash, sink):
    store = flash_store(card, sink)
    for seq in range(3):
        store.write_record(data(seq))
    flash.fail_remove = EIO
    store.mount()
    assert sink.reasons == ["flash_clear"]

    flash.fail_remove = None
    store.remount()
    # Duplicates, which the pipeline resolves; nothing is lost.
    assert arrival_order(log_lines(card)) == [0, 1, 2, "flash_clear", 0, 1, 2]
    assert not flash.exists(0)


def test_card_failure_during_the_flash_drain_keeps_flash(card, flash, sink):
    store = flash_store(card, sink)
    store.mount()
    lines = [storage_module._dumps(data(seq)) for seq in range(3)]
    for line in lines:
        assert store._flash_append(line)
    store._log_file = FailingFile(store._log_file, fail_write=EIO)

    assert store._drain_buffers() is False
    assert store.state_name == "DEGRADED"
    # Nothing deleted; the drain err record joined the lines in flash.
    assert flash.lines(0)[:3] == lines
    assert arrival_order(flash.lines(0)) == [0, 1, 2, "drain"]

    assert store.mount() is True
    assert arrival_order(log_lines(card)) == [0, 1, 2, "drain"]
    assert not flash.exists(0)


def test_flash_off_keeps_everything_in_ram(card, flash):
    store = flash_store(card, flash_bytes=0)
    line = store.write_record(data(0))
    assert store._buffer == [line]
    assert store.flash_buffer_bytes == 0
    assert not flash.exists(0)


# ---------------------------------------------------------------------
# position and read_lines
# ---------------------------------------------------------------------


def log_file(card: FakeSdDriver, number: int) -> Path:
    return Path(card.root) / "log" / f"{number:05d}.jsonl"


def read_all(store: Storage, pos: tuple, chunk: int) -> tuple:
    lines: list[str] = []
    while True:
        got, pos = store.read_lines(pos, chunk)
        assert len(got) <= chunk
        if not got:
            return lines, pos
        lines += got


def test_position_is_none_unless_connected(store):
    assert store.position is None
    store.mount()
    assert store.position == (0, 0)
    store.unmount()
    assert store.position is None


def test_position_is_the_end_of_the_newest_file(store, card, monkeypatch):
    monkeypatch.setattr(storage_module, "LOG_ROTATE_BYTES", 100)
    store.mount()
    for seq in range(12):
        store.write_record(data(seq), flush=True)
        number, offset = store.position
        assert number == len(log_files(card)) - 1
        assert offset == log_file(card, number).stat().st_size


def test_position_counts_bytes_not_characters(store, card):
    store.mount()
    # MicroPython's json writes non-ASCII as is; CPython's would escape it.
    store._write('{"k":"data","unit":"°C"}', True)
    assert store.position == (0, log_file(card, 0).stat().st_size)
    assert store.position[1] == len('{"k":"data","unit":"°C"}') + 2


def test_read_lines_from_position_sees_only_later_lines(store, card):
    store.mount()
    store.write_record(data(0), flush=True)
    pos = store.position
    line = store.write_record(data(1), flush=True)
    assert store.read_lines(pos, 10) == ([line], store.position)


def test_read_lines_walks_forward_across_rotated_files(store, card, monkeypatch):
    monkeypatch.setattr(storage_module, "LOG_ROTATE_BYTES", 100)
    store.mount()
    start = store.position
    lines = [store.write_record(data(seq)) for seq in range(20)]
    store._flush()
    assert len(log_files(card)) > 2

    got, pos = read_all(store, start, 3)
    assert got == lines
    assert pos == store.position


def test_read_lines_respects_max_lines(store, card):
    store.mount()
    lines = [store.write_record(data(seq)) for seq in range(5)]
    store._flush()
    first, pos = store.read_lines((0, 0), 2)
    assert first == lines[:2]
    assert store.read_lines(pos, 0) == ([], pos)
    rest, _ = store.read_lines(pos, 10)
    assert rest == lines[2:]


def test_read_lines_skips_repaired_fragments(store, card):
    write_log(card, '{"k":"data","seq":0}\n{"k":"data","se')
    store.mount()
    line = store.write_record(data(1), flush=True)
    got, _ = store.read_lines((0, 0), 10)
    assert arrival_order(got) == [0, "repaired unfinished last line", 1]
    assert got[-1] == line


def test_read_lines_from_the_middle_of_a_line_skips_its_tail(store, card):
    store.mount()
    store.write_record(data(0))
    line = store.write_record(data(1), flush=True)
    assert store.read_lines((0, 5), 10)[0] == [line]


def test_read_lines_stops_before_an_unfinished_last_line(store, card):
    store.mount()
    line = store.write_record(data(0), flush=True)
    store._file().write(b'{"k":"data","se')  # being written
    store._file().flush()

    got, pos = store.read_lines((0, 0), 10)
    assert got == [line]
    assert pos == (0, len(line) + 1)

    store._file().write(b'q":1}\n')
    store._file().flush()
    assert store.read_lines(pos, 10)[0] == ['{"k":"data","seq":1}']


def test_read_lines_skips_a_fragment_at_the_end_of_an_older_file(
    store, card, monkeypatch
):
    # A full file with a broken last line is never reopened, so no mount
    # ever closes the fragment.
    write_log(card, '{"k":"data","seq":0}\n{"k":"da')
    monkeypatch.setattr(storage_module, "LOG_ROTATE_BYTES", 10)
    store.mount()
    line = store.write_record(data(1), flush=True)
    got, _ = store.read_lines((0, 0), 10)
    assert got == ['{"k":"data","seq":0}', line]


def test_read_lines_moves_past_a_missing_file(store, card, monkeypatch):
    monkeypatch.setattr(storage_module, "LOG_ROTATE_BYTES", 40)
    store.mount()
    lines = [store.write_record(data(seq), flush=True) for seq in range(6)]
    log_file(card, 1).unlink()
    got, _ = read_all(store, (1, 0), 10)
    assert got == lines[4:]


def test_read_lines_needs_the_card(store):
    assert store.read_lines((0, 0), 5) == ([], (0, 0))


def fail_second_handle(monkeypatch, errno_code, after_lines=0):
    """
    Makes read_lines' handle on the card log fail as given.

    Only "rb" opens of log files are affected, which read_lines alone does
    once the card is mounted. With after_lines the open works and readline
    fails after that many lines.
    """
    real_open = open

    class Failing:
        def __init__(self, inner):
            self._inner, self._left = inner, after_lines

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._inner.close()
            return False

        def seek(self, offset):
            return self._inner.seek(offset)

        def readline(self):
            if self._left == 0:
                raise OSError(errno_code, os.strerror(errno_code))
            self._left -= 1
            return self._inner.readline()

    def second_handle(path, mode="r", *args, **kwargs):
        if mode == "rb" and path.endswith(".jsonl") and "/log/" in path:
            if after_lines == 0:
                raise OSError(errno_code, os.strerror(errno_code))
            return Failing(real_open(path, mode, *args, **kwargs))
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(storage_module, "open", second_handle, raising=False)


@pytest.mark.parametrize("code", [ENODEV, EBUSY])
def test_read_lines_degrades_when_the_card_is_gone(
    store, card, sink, monkeypatch, code
):
    store.mount()
    line = store.write_record(data(0), flush=True)
    fail_second_handle(monkeypatch, code)
    assert store.read_lines((0, 0), 5) == ([], (0, 0))
    assert store.state_name == "DEGRADED"
    assert sink.calls == [("storage", "read_lines", code, "DEGRADED")]
    assert log_lines(card) == [line]


@pytest.mark.parametrize("code", [EIO, EACCES, EMFILE])
def test_a_refused_second_handle_is_not_now(store, card, sink, monkeypatch, code):
    store.mount()
    store.write_record(data(0), flush=True)
    fail_second_handle(monkeypatch, code)
    assert store.read_lines((0, 0), 5) == ([], (0, 0))
    assert store.state_name == "CONNECTED"
    assert sink.calls == [("storage", "read_lines_skipped", code, "CONNECTED")]
    # The card keeps working for writes; the receiver's err record is one too.
    store.write_record(data(1), flush=True)
    kinds = [kind_of(line) for line in log_lines(card)]
    assert kinds == ["data", "err", "data"]


def test_not_now_is_reported_once(store, card, sink, monkeypatch):
    store.mount()
    store.write_record(data(0), flush=True)
    fail_second_handle(monkeypatch, EIO)
    for _ in range(3):
        store.read_lines((0, 0), 5)
    assert sink.reasons == ["read_lines_skipped"]


def test_a_read_failure_mid_file_returns_what_was_read(store, card, sink, monkeypatch):
    store.mount()
    lines = [store.write_record(data(i), flush=True) for i in range(4)]
    fail_second_handle(monkeypatch, EIO, after_lines=2)
    got, pos = store.read_lines((0, 0), 10)
    assert got == lines[:2]
    assert pos == (0, sum(len(x) + 1 for x in lines[:2]))
    assert store.state_name == "CONNECTED"

    # Once the handle works again, reading continues without gap or repeat.
    # The receiver's err record about the failure was appended meanwhile.
    monkeypatch.undo()
    monkeypatch.setattr(storage_module, "LOG_DIR", str(Path(card.root) / "log"))
    got2, _ = store.read_lines(pos, 10)
    assert got + [x for x in got2 if kind_of(x) == "data"] == lines
    assert [kind_of(x) for x in got2].count("err") == 1


# ---------------------------------------------------------------------
# Datenspec validation: every line Storage produces is a valid record
# ---------------------------------------------------------------------


def assert_valid(lines: list[str]) -> None:
    assert lines
    for line in lines:
        parse_record(line, forbid_extra=True)


def kind_of(line: str) -> str | None:
    """The record kind, or None for a line a reader would skip."""
    try:
        return json.loads(line).get("k")
    except json.JSONDecodeError:
        return None


def all_lines(store: Storage, card: FakeSdDriver) -> list[str]:
    """What has reached the card plus what still waits for it."""
    if store.state == CONNECTED:
        store._flush()
    in_flash: list[str] = []
    for path in storage_module.LOG_FLASH_BUFFER_PATHS:
        if os.path.exists(path):
            in_flash += Path(path).read_text().splitlines()
    return log_lines(card) + in_flash + list(store._buffer)


def scenario_mount_failure(store, card, monkeypatch):
    card.fail_mount = ENODEV
    store.mount()


def scenario_serialise(store, card, monkeypatch):
    store.mount()
    store.write_record({"k": "data", "bad": object()})


def scenario_write_failure(store, card, monkeypatch):
    store.mount()
    store._log_file = FailingFile(store._log_file, fail_write=EIO)
    store.write_record(spec_example("data"))


def scenario_flush_failure(store, card, monkeypatch):
    store.mount()
    store._log_file = FailingFile(store._log_file, fail_flush=EIO)
    store.write_record(spec_example("run"), flush=True)


def scenario_overflow(store, card, monkeypatch):
    store._buffer_cap = 2
    for i in range(5):
        store.write_record(dict(spec_example("data"), seq=i))
    store.mount()


def scenario_tail_repair(store, card, monkeypatch):
    write_log(card, '{"v":2,"k":"da')
    store.mount()


def scenario_statvfs_failure(store, card, monkeypatch):
    store.mount()
    fake_statvfs(monkeypatch, error=EIO)
    store.info_sd()


def scenario_unmount_flush_failure(store, card, monkeypatch):
    store.mount()
    store._log_file = FailingFile(store._log_file, fail_flush=EIO)
    store.unmount()


@pytest.mark.parametrize(
    "scenario",
    [
        scenario_mount_failure,
        scenario_serialise,
        scenario_write_failure,
        scenario_flush_failure,
        scenario_overflow,
        scenario_tail_repair,
        scenario_statvfs_failure,
        scenario_unmount_flush_failure,
    ],
    ids=lambda f: f.__name__.removeprefix("scenario_"),
)
def test_every_error_path_produces_valid_err_records(
    store, card, sink, monkeypatch, scenario
):
    scenario(store, card, monkeypatch)
    assert sink.calls, "the scenario reported nothing"
    lines = all_lines(store, card)
    errs = [line for line in lines if kind_of(line) == "err"]
    assert len(errs) == len(sink.calls)
    assert_valid(errs)


def flash_scenario_write(store, card, flash):
    store.write_record(spec_example("data"))
    flash.fail_write = ENOSPC
    store.write_record(spec_example("data"))


def flash_scenario_load(store, card, flash):
    flash.fail_open = EIO
    store.write_record(spec_example("data"))


def flash_scenario_switch(store, card, flash):
    # Every line fills a half, so every write switches.
    store._flash_cap = 2 * (len(storage_module._dumps(spec_example("data"))) + 1)
    store.write_record(spec_example("data"))
    store.write_record(spec_example("data"))
    flash.fail_remove = EIO
    store.write_record(spec_example("data"))


def flash_scenario_read(store, card, flash):
    store.write_record(spec_example("data"))
    flash.fail_read = EIO
    store.mount()


def flash_scenario_clear(store, card, flash):
    store.write_record(spec_example("data"))
    flash.fail_remove = EIO
    store.mount()


def flash_scenario_repair(store, card, flash):
    Path(flash.paths[0]).write_text('{"v":2,"k":"da')
    store.write_record(spec_example("data"))


def flash_scenario_overflow(store, card, flash):
    store._flash_cap = 4 * (len(storage_module._dumps(spec_example("data"))) + 1)
    for i in range(10):
        store.write_record(dict(spec_example("data"), seq=i))
    store.mount()


@pytest.mark.parametrize(
    "scenario",
    [
        flash_scenario_write,
        flash_scenario_load,
        flash_scenario_switch,
        flash_scenario_read,
        flash_scenario_clear,
        flash_scenario_repair,
        flash_scenario_overflow,
    ],
    ids=lambda f: f.__name__.removeprefix("flash_scenario_"),
)
def test_every_flash_error_path_produces_valid_err_records(
    card, sink, flash, scenario
):
    store = flash_store(card, sink)
    scenario(store, card, flash)
    assert sink.calls, "the scenario reported nothing"
    lines = all_lines(store, card)
    errs = [line for line in lines if kind_of(line) == "err"]
    assert len(errs) == len(sink.calls)
    assert_valid(errs)


def test_valid_lines_on_the_card(store, card):
    """The repaired fragment is the only line a reader has to skip."""
    write_log(card, '{"v":2,"k":"da')
    store.mount()
    for kind in ("data", "run", "info", "tele", "err"):
        for line in (EXAMPLES / f"{kind}.jsonl").read_text().splitlines():
            store.write_record(json.loads(line))
    store._flush()
    fragment, *rest = log_lines(card)
    assert fragment == '{"v":2,"k":"da'
    assert_valid(rest)


def tele_with_storage_groups(store: Storage) -> str:
    record = spec_example("tele")
    record.update(sd=store.tele_sd(), buf=store.tele_buf())
    return json.dumps(record)


def test_tele_groups_validate_in_every_state(card, monkeypatch):
    store = small_store(card, cap=3)
    lines = [tele_with_storage_groups(store)]  # DISCONNECTED, empty
    for seq in range(5):
        store.write_record({"k": "data", "seq": seq})
    lines.append(tele_with_storage_groups(store))  # full buffer
    store.mount()
    lines.append(tele_with_storage_groups(store))  # CONNECTED
    fake_statvfs(monkeypatch, error=EIO)
    store.info_sd()
    lines.append(tele_with_storage_groups(store))  # DEGRADED
    assert_valid(lines)


def test_info_sd_validates_with_and_without_card(store, monkeypatch):
    def info_line() -> str:
        return json.dumps(dict(spec_example("info"), sd=store.info_sd()))

    without = info_line()
    store.mount()
    fake_statvfs(monkeypatch, StatVfs(32768, 976_562, 946_044))
    with_card = info_line()
    assert json.loads(without)["sd"] is None
    assert_valid([without, with_card])


# ---------------------------------------------------------------------
# Runs without typing, like on MicroPython
# ---------------------------------------------------------------------


def test_storage_imports_without_typing(monkeypatch):
    """MicroPython has no typing module; the annotations must not need it."""
    import importlib
    import sys

    monkeypatch.setitem(sys.modules, "typing", None)  # import typing -> error
    for name in ("storage", "drivers.sd"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    fresh = importlib.import_module("storage")
    assert fresh.TYPE_CHECKING is False
    assert "TextIO" not in vars(fresh)


# ---------------------------------------------------------------------
# Binary log, one encoding per line
# ---------------------------------------------------------------------


class RecordingFile:
    """Wraps the log file and records the type of everything written."""

    def __init__(self, inner):
        self._inner = inner
        self.types: list = []

    def write(self, chunk):
        self.types.append(type(chunk))
        return self._inner.write(chunk)

    def flush(self):
        return self._inner.flush()

    def close(self):
        return self._inner.close()


def test_the_log_is_written_as_bytes(store, card):
    store.mount()
    assert "b" in store._file().mode
    store._log_file = RecordingFile(store._log_file)
    store.write_record(data(0), flush=True)
    assert store._log_file.types and set(store._log_file.types) == {bytes}


def test_non_ascii_survives_card_and_flash_byte_for_byte(card, flash, monkeypatch):
    # MicroPython's json.dumps writes non-ASCII as UTF-8; CPython's escapes it
    # by default, which would make this line pure ASCII on the host.
    monkeypatch.setattr(
        storage_module,
        "_dumps",
        lambda record: json.dumps(record, separators=(",", ":"), ensure_ascii=False),
    )
    store = flash_store(card)
    line = store.write_record({"k": "log", "msg": "Wärme 21 °C"})  # into flash
    assert len(line.encode()) > len(line)  # really multi-byte
    assert store.flash_buffer_bytes == len(line.encode()) + 1
    store.mount()  # the flash drain copies the bytes straight through
    raw = (Path(card.root) / "log" / "00000.jsonl").read_bytes()
    assert raw == line.encode() + b"\n"
    assert store.position == (0, len(raw))


# ---------------------------------------------------------------------
# err.code is always an integer
# ---------------------------------------------------------------------


def test_a_driver_message_becomes_code_minus_one(store, card, sink, monkeypatch):
    """The vendored sdcard driver raises OSError("no SD card")."""

    def no_card(mount_point):
        raise OSError("no SD card")

    monkeypatch.setattr(card, "mount", no_card)
    store.mount()
    assert sink.calls == [("storage", "mounting", -1, "DEGRADED")]
    [err] = err_records(store._buffer + flash_lines_or_empty(store))
    parse_record(json.dumps(err), forbid_extra=True)


def flash_lines_or_empty(store: Storage) -> list[str]:
    lines: list[str] = []
    for path in storage_module.LOG_FLASH_BUFFER_PATHS:
        try:
            with open(path) as f:
                lines.extend(f.read().splitlines())
        except FileNotFoundError:
            pass
    return lines
