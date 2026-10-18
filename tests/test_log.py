"""
log: debug on the console only, everything above as a log record the data
spec accepts, and no failure of delivery that reaches the caller.
"""

import json

import log as log_module
import pytest
import records
from datenspec.models import parse_record
from log import Logger
from records import RecordBuilder

DEV = "e6614104032b5a2c"
FW = "1.0.0+f33c1c4"


@pytest.fixture
def builder():
    return RecordBuilder(DEV, FW, 3, now_ms=lambda: 1204)


@pytest.fixture
def sent():
    return []


@pytest.fixture
def logger(builder, sent):
    logger = Logger(build=builder.build)
    logger.attach(sent.extend)
    return logger


def check(record: dict) -> None:
    parse_record(json.dumps(record), forbid_extra=True)


def test_info_becomes_a_valid_log_record(logger, sent, capsys):
    logger("info", "app", "boot complete", {"reset_cause": "PWRON_RESET"})

    assert len(sent) == 1
    record = sent[0]
    check(record)
    assert record["k"] == "log"
    assert record["lvl"] == "info"
    assert record["module"] == "app"
    assert record["msg"] == "boot complete"
    assert record["ctx"] == {"reset_cause": "PWRON_RESET"}
    assert "info app: boot complete" in capsys.readouterr().out


def test_ctx_is_null_when_not_given(logger, sent):
    logger("warn", "wifi", "no network")
    check(sent[0])
    assert sent[0]["ctx"] is None


@pytest.mark.parametrize("lvl", ["info", "warn", "error"])
def test_every_level_above_debug_is_recorded(logger, sent, lvl):
    logger(lvl, "app", "message")
    assert [record["lvl"] for record in sent] == [lvl]


def test_debug_only_reaches_the_console(logger, sent, capsys):
    logger("debug", "app", "leds up", {"pio": 1})
    assert sent == []
    assert "debug app: leds up" in capsys.readouterr().out
    assert logger.dropped == 0


def test_seq_counts_per_boot_for_log(logger, sent):
    logger("info", "app", "one")
    logger("info", "app", "two")
    assert [record["seq"] for record in sent] == [0, 1]


def test_unknown_level_is_refused(logger):
    with pytest.raises(ValueError):
        logger("fatal", "app", "message")


def test_before_attach_messages_are_printed_only(builder, capsys):
    logger = Logger(build=builder.build)
    logger("info", "app", "early")
    assert "info app: early" in capsys.readouterr().out
    assert logger.dropped == 0


def test_before_records_init_messages_are_printed_and_counted(
    sent, capsys, monkeypatch
):
    monkeypatch.setattr(records, "_builder", None)
    logger = Logger()
    logger.attach(sent.extend)

    logger("info", "app", "early")

    assert sent == []
    assert logger.dropped == 1
    assert "info app: early" in capsys.readouterr().out


def test_a_message_logged_while_delivering_is_printed_only(builder, sent, capsys):
    logger = Logger(build=builder.build)

    def emit(built):
        # Something on the way to the card logs again.
        logger("warn", "storage", "nested")
        sent.extend(built)

    logger.attach(emit)
    logger("info", "app", "outer")

    assert [record["msg"] for record in sent] == ["outer"]
    assert logger.dropped == 1
    assert "warn storage: nested" in capsys.readouterr().out


def test_module_log_uses_the_firmware_builder(sent, monkeypatch):
    monkeypatch.setattr(log_module, "_logger", Logger())
    records.init(DEV, FW, 5, now_ms=lambda: 0)
    log_module.attach(sent.extend)

    log_module.log("info", "app", "boot complete")

    assert sent[0]["boot"] == 5
    check(sent[0])
