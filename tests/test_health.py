"""
info and tele: their bodies pass the data spec with the real Storage, uplink
and NTP client behind them, and tele keeps its own interval.
"""

import json

import health
import pytest
import storage as storage_module
from datenspec.models import parse_record
from drivers.leds import describe
from fake_mqtt import FakeClient
from fake_sd import FakeFlash, FakeSdDriver
from health import (
    Telemetry,
    cpu_temp,
    ds18b20_rom,
    info_body,
    reset_cause,
    sensors_group,
    smux_channels,
    wlan_group,
)
from net.mqtt import MQTT_Handler
from net.ntp import NtpClient
from records import RecordBuilder
from run_profile import profiles_info
from storage import Storage

DEV = "e6614104032b5a2c"
FW = "1.0.0+f33c1c4"
ROM = "28ff641e8016043c"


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
def builder():
    return RecordBuilder(DEV, FW, 3, now_ms=lambda: 61_000)


def check(record: dict) -> None:
    parse_record(json.dumps(record), forbid_extra=True)


class FakeWlan:
    def __init__(self, connected=True, rssi=-61, ssid="lab", fail=False):
        self.connected = connected
        self.rssi = rssi
        self.ssid = ssid
        self.fail = fail

    def isconnected(self):
        return self.connected

    def status(self, param):
        if self.fail:
            raise OSError(1)
        assert param == "rssi"
        return self.rssi

    def config(self, param):
        assert param == "ssid"
        return self.ssid


class FakeAdc:
    def __init__(self, counts):
        self.counts = counts

    def read_u16(self):
        return self.counts


class FakeMachine:
    PWRON_RESET = 1
    WDT_RESET = 3

    def __init__(self, cause):
        self.cause = cause

    def reset_cause(self):
        return self.cause


# ---------------------------------------------------------------------
# info
# ---------------------------------------------------------------------


def info(sd, rom=ROM, found=True) -> dict:
    return info_body(
        sensors_group(found, found, found),
        rom,
        describe(10_000),
        profiles_info(),
        sd,
        "PWRON_RESET",
    )


class TestInfo:
    def test_passes_the_spec_with_a_card(self, builder):
        record = builder.build("info", info({"total": 32 * 10**9, "free": 31 * 10**9}))
        check(record)
        assert record["tcs3448"] == {"smux_mode": 18, "agc": False}
        assert record["ds18b20"] == {"resolution_bits": 12, "rom": ROM}
        assert [led["id"] for led in record["leds"]] == ["nir", "blue", "vis"]

    def test_passes_the_spec_without_card_or_sensors(self, builder):
        record = builder.build("info", info(None, rom=None, found=False))
        check(record)
        assert record["sd"] is None
        assert record["sensors"] == {"ds18b20": False, "dht22": False, "tcs3448": False}

    def test_sd_from_a_mounted_card(self, builder, card):
        store = Storage(driver=card, mount_point=card.root, flash_bytes=0)
        assert store.mount()
        check(builder.build("info", info(store.info_sd())))

    def test_rom_only_for_exactly_one_sensor(self):
        assert ds18b20_rom([ROM]) == ROM
        assert ds18b20_rom([]) is None
        assert ds18b20_rom([ROM, "28aa000000000001"]) is None

    def test_smux_mode_as_channel_count(self):
        assert smux_channels(0) == 6
        assert smux_channels(2) == 12
        assert smux_channels(3) == 18

    def test_reset_cause_by_name(self):
        assert reset_cause(FakeMachine(3)) == "WDT_RESET"
        assert reset_cause(FakeMachine(1)) == "PWRON_RESET"
        assert reset_cause(FakeMachine(9)) == "UNKNOWN_9"


# ---------------------------------------------------------------------
# tele
# ---------------------------------------------------------------------


@pytest.fixture
def parts(card):
    FakeClient.instances = []
    store = Storage(driver=card, mount_point=card.root, flash_bytes=0)
    uplink = MQTT_Handler(device_id=DEV, broker="broker", client_factory=FakeClient)
    ntp = NtpClient(server="192.0.2.1", now_ms=lambda: 0)
    return store, uplink, ntp


def telemetry(parts, wlan=None, now=lambda: 0) -> Telemetry:
    store, uplink, ntp = parts
    return Telemetry(
        store,
        uplink,
        ntp,
        wlan,
        now_ms=now,
        read_mem=lambda: 81_234,
        read_temp=lambda: 31.2,
    )


class TestTele:
    def test_disconnected_device_passes_the_spec(self, builder, parts):
        record = builder.build("tele", telemetry(parts).body())
        check(record)
        assert record["sys"] == {"mem_free": 81_234, "cpu_temp": 31.2, "vsys": None}
        assert record["wlan"] is None
        assert record["ntp"] is None
        assert record["mqtt"]["state"] == "DISCONNECTED"
        assert record["sd"] == {"state": "DISCONNECTED"}

    def test_connected_device_passes_the_spec(self, builder, parts):
        store, uplink, ntp = parts
        assert store.mount()
        assert uplink.connect()
        ntp._sync = (8_412, 1_759_140_008_412)
        ntp._last_corr_ms = 87

        record = builder.build("tele", telemetry(parts, FakeWlan()).body())

        check(record)
        assert record["wlan"] == {"rssi": -61, "ssid": "lab"}
        assert record["mqtt"]["state"] == "CONNECTED"
        assert record["sd"] == {"state": "CONNECTED"}
        assert record["ntp"] == {"last_up": 8.412, "last_corr": 0.087}

    def test_due_once_per_interval_on_its_own_grid(self, parts):
        now = [0]
        tele = telemetry(parts, now=lambda: now[0])
        assert not tele.due()
        now[0] = 60_000
        assert tele.due()
        assert not tele.due()
        now[0] = 125_000  # a late cycle
        assert tele.due()
        now[0] = 180_000  # still due on the 60 s grid, not at 185 s
        assert tele.due()

    def test_due_restarts_after_an_outage_instead_of_bursting(self, parts):
        now = [0]
        tele = telemetry(parts, now=lambda: now[0])
        now[0] = 400_000
        assert tele.due()
        assert not tele.due()
        now[0] = 459_999
        assert not tele.due()
        now[0] = 460_000
        assert tele.due()


class TestWlan:
    def test_associated(self):
        assert wlan_group(FakeWlan()) == {"rssi": -61, "ssid": "lab"}

    def test_null_without_interface_or_association(self):
        assert wlan_group(None) is None
        assert wlan_group(FakeWlan(connected=False)) is None

    def test_null_when_the_driver_refuses(self):
        assert wlan_group(FakeWlan(fail=True)) is None


def test_cpu_temp_at_the_datasheet_reference():
    counts = round(0.706 / 3.3 * 65535)
    assert cpu_temp(FakeAdc(counts)) == 27.0


def test_cpu_temp_rises_as_the_voltage_falls():
    counts = round((0.706 - 10 * 0.001721) / 3.3 * 65535)
    assert cpu_temp(FakeAdc(counts)) == pytest.approx(37.0, abs=0.1)


def test_mem_free_collects_first(monkeypatch):
    calls = []
    monkeypatch.setattr(health.gc, "collect", lambda: calls.append("collect"))
    monkeypatch.setattr(
        health.gc, "mem_free", lambda: calls.append("mem_free") or 1, raising=False
    )
    assert health.mem_free() == 1
    assert calls == ["collect", "mem_free"]
