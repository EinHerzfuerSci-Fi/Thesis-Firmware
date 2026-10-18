import json
from pathlib import Path

import datenspec_const as dc
import pytest
import records
import storage as storage_module
from datenspec.models import parse_record
from errors import ErrorReporter
from fake_mqtt import FakeClient
from fake_sd import EIO, ENODEV, FailingFile, FakeFlash, FakeSdDriver
from net.mqtt import MQTT_Handler
from records import RecordBuilder
from storage import Storage
from umqtt.simple import MQTTException

DEV = "e6614104032b5a2c"
FW = "1.0.0+f33c1c4"
T_ERR = dc.T_ERR.format(device_id=DEV).encode()


@pytest.fixture(autouse=True)
def flash(tmp_path, monkeypatch):
    """The flash buffer in tmp_path, so no test touches the host's root."""
    fake = FakeFlash(str(tmp_path / "flash"))
    fake.install(monkeypatch, storage_module)
    return fake


@pytest.fixture
def card(tmp_path, monkeypatch):
    root = tmp_path / "sd"
    monkeypatch.setattr(storage_module, "LOG_DIR", str(root / "log"))
    return FakeSdDriver(str(root))


@pytest.fixture
def clients():
    FakeClient.instances = []
    return FakeClient.instances


@pytest.fixture
def builder():
    return RecordBuilder(DEV, FW, 3, now_ms=lambda: 1234)


@pytest.fixture
def wired(card, clients, builder):
    """Storage and uplink with one reporter, wired the way the firmware does."""
    reporter = ErrorReporter(build=builder.build)
    store = Storage(
        driver=card, mount_point=card.root, on_error=reporter, flash_bytes=0
    )
    uplink = MQTT_Handler(
        device_id=DEV, broker="broker", on_error=reporter, client_factory=FakeClient
    )
    reporter.attach(store, uplink)
    return reporter, store, uplink


def card_lines(card: FakeSdDriver) -> list[str]:
    log_dir = Path(card.root) / "log"
    if not log_dir.exists():
        return []
    lines: list[str] = []
    for path in sorted(log_dir.iterdir()):
        lines.extend(path.read_text().splitlines())
    return lines


def published_errs(clients) -> list[bytes]:
    return [
        msg for c in clients for (topic, msg, _, _) in c.published if topic == T_ERR
    ]


def check(line: str) -> dict:
    parse_record(line, forbid_extra=True)
    return json.loads(line)


# ---------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------


def test_mqtt_error_is_stored_and_published_as_the_same_line(wired, card, clients):
    reporter, store, uplink = wired
    assert store.mount()
    assert uplink.connect()

    uplink._fail("recv", 104)  # connection reset while receiving
    assert uplink.connect()  # the record is only published once back online

    [line] = [ln for ln in card_lines(card) if '"k":"err"' in ln]
    err = check(line)
    assert (err["module"], err["reason"], err["code"], err["state"]) == (
        "mqtt",
        "recv",
        104,
        "DEGRADED",
    )
    assert (err["dev"], err["fw"], err["boot"], err["run"]) == (DEV, FW, 3, None)
    assert reporter.dropped == 0


def test_published_line_is_byte_identical_to_card(wired, card, clients):
    reporter, store, uplink = wired
    assert uplink.connect()
    card.fail_mount = ENODEV
    assert not store.mount()  # storage error while the uplink is up

    [msg] = published_errs(clients)
    err = check(msg.decode())
    assert (err["module"], err["reason"], err["code"]) == (
        "storage",
        "mounting",
        ENODEV,
    )

    card.fail_mount = None
    assert store.mount()  # the buffered line replays onto the card
    assert msg.decode() in card_lines(card)


def test_err_records_are_flushed_at_once(wired, card):
    reporter, store, uplink = wired
    assert store.mount()
    reporter("mqtt", "connect", 113, "DEGRADED")
    # Readable on the card without any further write or flush.
    assert [check(ln)["reason"] for ln in card_lines(card)] == ["connect"]


def test_seq_counts_err_records_per_boot(wired, card):
    reporter, store, uplink = wired
    assert store.mount()
    for code in (1, 2, 3):
        reporter("mqtt", "connect", code, "DEGRADED")
    assert [check(ln)["seq"] for ln in card_lines(card)] == [0, 1, 2]


# ---------------------------------------------------------------------
# Failure paths
# ---------------------------------------------------------------------


def test_broker_down_still_stores_the_record(wired, card, clients):
    reporter, store, uplink = wired
    assert store.mount()
    uplink._client_factory = _refusing
    assert not uplink.connect()

    [line] = card_lines(card)
    assert check(line)["reason"] == "connect_refused"
    assert published_errs(clients) == []


def _refusing(**kwargs) -> FakeClient:
    client = FakeClient(**kwargs)
    client.fail_connect = MQTTException(5)
    return client


def test_card_failing_on_the_mqtt_err_record_is_reported_too(wired, card, clients):
    """Cross-module: a card error while storing the broker's err record."""
    reporter, store, uplink = wired
    assert store.mount()
    assert uplink.connect()
    store._log_file = FailingFile(store._log_file, fail_write=EIO)

    reporter("mqtt", "recv", 104, "DEGRADED")

    reasons = [check(m.decode())["module"] for m in published_errs(clients)]
    # The card's own error goes out first, from inside the mqtt record's write.
    assert reasons == ["storage", "mqtt"]


def test_before_records_init_errors_are_printed_and_counted(card, capsys, monkeypatch):
    monkeypatch.setattr(records, "_builder", None)
    reporter = ErrorReporter()
    store = Storage(driver=card, mount_point=card.root, flash_bytes=0)
    reporter.attach(store)

    reporter("storage", "mounting", ENODEV, "DEGRADED")

    assert "err storage mounting" in capsys.readouterr().out
    assert reporter.dropped == 1
    assert list(store._buffer) == []


def test_unattached_reporter_only_prints(builder, capsys):
    reporter = ErrorReporter(build=builder.build)
    reporter("mqtt", "connect", 113, "DEGRADED")
    assert "err mqtt connect 113 DEGRADED" in capsys.readouterr().out
    assert reporter.dropped == 1


def test_uses_the_firmware_builder_by_default(card, monkeypatch):
    monkeypatch.setattr(records, "_builder", None)
    records.init(DEV, FW, 9, now_ms=lambda: 0)
    reporter = ErrorReporter()
    store = Storage(driver=card, mount_point=card.root, flash_bytes=0)
    reporter.attach(store)
    assert store.mount()

    reporter("storage", "write", EIO, "CONNECTED")
    assert check(card_lines(card)[0])["boot"] == 9
