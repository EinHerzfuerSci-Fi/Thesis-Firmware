"""
Alarms on the DHT22: transitions with hysteresis, and alert records the data
spec accepts inside and outside a run.
"""

import json

import pytest
from alarms import Alarm, Alarms
from datenspec.models import parse_record
from records import RecordBuilder

DEV = "e6614104032b5a2c"
FW = "1.0.0+f33c1c4"


@pytest.fixture
def builder():
    return RecordBuilder(DEV, FW, 3, now_ms=lambda: 1000)


def check(record: dict) -> None:
    parse_record(json.dumps(record), forbid_extra=True)


def thesis_alarms() -> list:
    """
    The three alarms of the data spec with the thresholds these tests use.

    Explicit rather than default_alarms(): the defaults come from config,
    which a device override or a retuned threshold changes, and the values
    asserted below must not move with them.
    """
    return [
        Alarm("temp_high", "t", 42.0, 1.0, above=True),
        Alarm("temp_low", "t", 2.0, 1.0, above=False),
        Alarm("humidity_high", "rh", 0.30, 0.03, above=True),
    ]


def air(t=20.0, rh=0.2) -> dict:
    return {"t": t, "rh": rh}


# ---------------------------------------------------------------------
# One alarm
# ---------------------------------------------------------------------


class TestAlarm:
    def test_high_raises_above_and_clears_below_the_hysteresis(self):
        alarm = Alarm("temp_high", "t", 42.0, 1.0, above=True)
        assert alarm.update(42.0) is None  # at the threshold is not above it
        assert alarm.update(42.1) == "raised"
        assert alarm.update(43.0) is None  # no repeat while raised
        assert alarm.update(41.5) is None  # back, but within the hysteresis
        assert alarm.update(40.9) == "cleared"
        assert alarm.update(40.0) is None

    def test_low_raises_below_and_clears_above_the_hysteresis(self):
        alarm = Alarm("temp_low", "t", 2.0, 1.0, above=False)
        assert alarm.update(1.9) == "raised"
        assert alarm.update(2.5) is None
        assert alarm.update(3.1) == "cleared"

    def test_failed_reading_changes_nothing(self):
        alarm = Alarm("temp_high", "t", 42.0, 1.0, above=True)
        alarm.update(43.0)
        assert alarm.update(None) is None
        assert alarm.raised


# ---------------------------------------------------------------------
# Alert records
# ---------------------------------------------------------------------


class TestAlarms:
    def test_outside_a_run_the_alert_has_no_ref_seq(self, builder):
        alarms = Alarms(thesis_alarms(), builder=builder)
        (record,) = alarms.check(air(rh=0.35), None, up_ms=5000)
        assert record["k"] == "alert"
        assert record["run"] is None
        assert record["ref_seq"] is None
        assert record["id"] == "humidity_high"
        assert record["state"] == "raised"
        assert record["src"] == "dht22"
        assert record["val"] == 0.35
        assert record["thr"] == 0.30
        assert record["up"] == 5.0
        check(record)

    def test_inside_a_run_the_alert_refers_to_its_data_record(self, builder):
        builder.start_run(7)
        data = builder.build(
            "data", {"m": {"ds18b20": None, "dht22": air(t=1.0), "tcs3448": None}}
        )
        alarms = Alarms(thesis_alarms(), builder=builder)
        (record,) = alarms.check(air(t=1.0), data["seq"])
        assert record["run"] == 7
        assert record["ref_seq"] == data["seq"]
        assert record["id"] == "temp_low"
        assert record["sev"] == "crit"
        check(record)

    def test_state_carries_from_outside_into_a_run(self, builder):
        alarms = Alarms(thesis_alarms(), builder=builder)
        alarms.check(air(t=45.0), None)
        builder.start_run(8)
        assert alarms.check(air(t=44.0), 0) == []  # still raised, no repeat
        (record,) = alarms.check(air(t=40.0), 1)
        assert record["state"] == "cleared"
        assert record["run"] == 8
        check(record)

    def test_one_reading_can_move_several_alarms(self, builder):
        alarms = Alarms(thesis_alarms(), builder=builder)
        built = alarms.check(air(t=45.0, rh=0.5), None)
        assert [r["id"] for r in built] == ["temp_high", "humidity_high"]
        assert alarms.raised == ["temp_high", "humidity_high"]
        assert [r["seq"] for r in built] == [0, 1]
        for record in built:
            check(record)

    def test_failed_sensor_builds_nothing(self, builder):
        alarms = Alarms(thesis_alarms(), builder=builder)
        assert alarms.check(None, None) == []
        assert alarms.check({"t": None, "rh": None}, None) == []

    def test_normal_air_builds_nothing(self, builder):
        assert Alarms(thesis_alarms(), builder=builder).check(air(), None) == []
