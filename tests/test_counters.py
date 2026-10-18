import errno

import counters
import pytest
from counters import CounterError, FatalCounterError, FlashCounter


@pytest.fixture
def path(tmp_path):
    return tmp_path / "boot.cnt"


def tmp_of(path):
    return path.with_name(path.name + ".tmp")


def counter(path, critical: bool = False) -> FlashCounter:
    return FlashCounter(str(path), critical=critical)


def failing_rename(code: int):
    """A stand-in for os.rename that fails like a full or broken flash."""

    def rename(src, dst):
        raise OSError(code)

    return rename


# ---------------------------------------------------------------------
# Normal operation
# ---------------------------------------------------------------------


def test_a_new_device_starts_at_zero_and_counts_up(path):
    c = counter(path)
    assert [c.next() for _ in range(3)] == [0, 1, 2]
    assert path.read_text() == "2\n"
    assert not tmp_of(path).exists()


def test_the_value_survives_a_reboot(path):
    counter(path).next()
    counter(path).next()
    assert counter(path).next() == 2  # a fresh instance, as after a reboot


def test_the_value_is_on_flash_before_it_is_handed_out(path, monkeypatch):
    seen = []
    real_rename = counters.os.rename

    def rename(src, dst):
        real_rename(src, dst)
        seen.append(path.read_text())

    monkeypatch.setattr(counters.os, "rename", rename)
    assert counter(path).next() == 0
    assert seen == ["0\n"]


@pytest.mark.parametrize("text, value", [("7", 8), (" 7 \n", 8), ("0\n", 1)])
def test_whitespace_around_the_number_is_accepted(path, text, value):
    path.write_text(text)
    assert counter(path).next() == value


# ---------------------------------------------------------------------
# Power loss around the rename
# ---------------------------------------------------------------------


def test_a_tmp_left_before_the_rename_is_ignored(path):
    # Power lost after tmp was written, before the rename: 99 was never
    # handed out, the file still holds the last value that was.
    path.write_text("3\n")
    tmp_of(path).write_text("99\n")
    assert counter(path).next() == 4


def test_a_broken_file_is_recovered_from_a_valid_tmp(path):
    path.write_text("garbage")
    tmp_of(path).write_text("7\n")
    assert counter(path).next() == 8
    assert path.read_text() == "8\n"


def test_a_missing_file_is_recovered_from_a_valid_tmp(path):
    tmp_of(path).write_text("5\n")
    assert counter(path).next() == 6


def test_a_missing_file_and_a_broken_tmp_is_a_new_device(path):
    # The very first write never reached the rename; nothing was handed out.
    tmp_of(path).write_text("x")
    assert counter(path).next() == 0


# ---------------------------------------------------------------------
# Broken files: never back to 0
# ---------------------------------------------------------------------


@pytest.mark.parametrize("text", ["", "garbage", "-1", "1.5", "0x10", "\n"])
def test_a_broken_file_without_tmp_is_an_error_and_left_alone(path, text):
    path.write_text(text)
    with pytest.raises(CounterError) as raised:
        counter(path).next()
    assert raised.type is CounterError
    assert (raised.value.reason, raised.value.code) == ("counter file corrupt", 22)
    assert raised.value.value is None
    assert path.read_text() == text  # evidence kept, nothing overwritten


def test_a_broken_file_with_a_broken_tmp_is_an_error(path):
    path.write_text("garbage")
    tmp_of(path).write_text("also garbage")
    with pytest.raises(CounterError, match="corrupt"):
        counter(path).next()


def test_a_file_that_cannot_be_read_is_not_treated_as_missing(path):
    path.mkdir()  # open() fails with EISDIR, not ENOENT
    with pytest.raises(CounterError) as raised:
        counter(path).next()
    assert raised.value.reason == "read failed"
    assert raised.value.code == errno.EISDIR


# ---------------------------------------------------------------------
# Write failures
# ---------------------------------------------------------------------


def test_a_failed_write_reports_the_unsecured_value(path, monkeypatch):
    path.write_text("4\n")

    monkeypatch.setattr(counters.os, "rename", failing_rename(errno.ENOSPC))
    with pytest.raises(CounterError) as raised:
        counter(path).next()
    assert (raised.value.reason, raised.value.code) == ("write failed", errno.ENOSPC)
    assert raised.value.value == 5
    assert path.read_text() == "4\n"  # the stored value did not move


def test_after_a_failed_write_the_value_is_offered_again(path, monkeypatch):
    path.write_text("4\n")
    monkeypatch.setattr(counters.os, "rename", failing_rename(errno.EIO))
    with pytest.raises(CounterError):
        counter(path).next()
    monkeypatch.undo()
    # 5 was never handed out by a successful next(), so it is not skipped.
    assert counter(path).next() == 5


# ---------------------------------------------------------------------
# Critical counters (boot)
# ---------------------------------------------------------------------


def test_a_broken_critical_counter_is_fatal(path):
    path.write_text("garbage")
    with pytest.raises(FatalCounterError) as raised:
        counter(path, critical=True).next()
    assert isinstance(raised.value, CounterError)
    assert raised.value.value is None
    assert raised.value.reason == "counter file corrupt"


def test_an_unreadable_critical_counter_is_fatal(path):
    path.mkdir()
    with pytest.raises(FatalCounterError, match="read failed"):
        counter(path, critical=True).next()


def test_a_failed_write_of_a_critical_counter_is_not_fatal(path, monkeypatch):
    # The value is known, only not secured: the device can still build headers.
    monkeypatch.setattr(counters.os, "rename", failing_rename(errno.ENOSPC))
    with pytest.raises(CounterError) as raised:
        counter(path, critical=True).next()
    assert raised.type is CounterError
    assert raised.value.value == 0


def test_a_new_critical_counter_is_not_an_error(path):
    assert counter(path, critical=True).next() == 0
