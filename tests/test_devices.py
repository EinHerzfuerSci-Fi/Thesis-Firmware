import importlib
import importlib.util
import sys
import types

import config
import pytest
from conftest import REPO_ROOT

_spec = importlib.util.spec_from_file_location(
    "check_devices", REPO_ROOT / "tools" / "check_devices.py"
)
check_devices = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_devices)


@pytest.fixture
def devices_file(tmp_path):
    def write(text: str):
        path = tmp_path / "devices.py"
        path.write_text(text)
        return path

    return write


@pytest.fixture
def reload_config():
    """Reloads config with a stand-in devices module, then restores defaults."""

    def load(**values):
        sys.modules["devices"] = types.SimpleNamespace(**values)
        return importlib.reload(config)

    yield load
    sys.modules.pop("devices", None)
    importlib.reload(config)


# ---------------------------------------------------------------------
# config.py
# ---------------------------------------------------------------------


def test_defaults_apply_without_devices():
    assert "devices" not in sys.modules
    assert config.SAMPLE_INTERVAL == 5
    assert config.DHT22_PIN_ID == 21


def test_local_devices_file_is_not_imported(tmp_path, monkeypatch):
    # Stands in for a developer's pico/devices.py, which is on sys.path.
    (tmp_path / "devices.py").write_text("SAMPLE_INTERVAL = 99\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("devices")
    assert importlib.reload(config).SAMPLE_INTERVAL == 5


def test_override_is_used(reload_config):
    cfg = reload_config(SAMPLE_INTERVAL=10, DHT22_PIN_ID=22)
    assert cfg.SAMPLE_INTERVAL == 10
    assert cfg.DHT22_PIN_ID == 22
    assert cfg.DS18B20_PIN_ID == 0  # not overridden


def test_led_pins_are_overridden_one_by_one(reload_config):
    cfg = reload_config(LED_BLUE_PIN_ID=19)
    assert cfg.LED_PIN_ID == {"nir": 16, "blue": 19, "vis": 18}


def test_derived_values_follow_override(reload_config):
    cfg = reload_config(SAMPLE_INTERVAL=10, BATTERY_POWERED=True)
    assert cfg.LOG_BUFFER_RECORDS == cfg.LOG_BUFFER_MINUTES * 60 // 10
    assert cfg.WIFI_POWER_MANAGEMENT == "PM_POWERSAVE"


def test_devices_module_is_released(reload_config):
    cfg = reload_config(SAMPLE_INTERVAL=10)
    assert "devices" not in sys.modules
    assert cfg._devices is None


def test_unknown_names_are_ignored(reload_config):
    cfg = reload_config(MQTT_PORT=1884)
    assert cfg.MQTT_PORT == 1883


# ---------------------------------------------------------------------
# tools/check_devices.py
# ---------------------------------------------------------------------


def test_overridable_reads_defaults_from_config():
    allowed = check_devices.overridable()
    assert allowed["SAMPLE_INTERVAL"] is int
    assert allowed["BATTERY_POWERED"] is bool
    assert allowed["ALERT_TEMPERATURE_HIGH"] is float
    assert allowed["WIFI_COUNTRY"] is str
    assert "MQTT_PORT" not in allowed


def test_example_passes():
    example = REPO_ROOT / "configs" / "devices" / "example.py"
    assert check_devices.check(example) == []


def test_literals_pass(devices_file):
    path = devices_file('"""doc"""\nSAMPLE_INTERVAL = 10\nALERT_TEMPERATURE_LOW = -5\n')
    assert check_devices.check(path) == []


@pytest.mark.parametrize(
    "text, message",
    [
        ("import machine\n", "only NAME = <literal>"),
        ("SAMPLE_INTERVAL = 2 * 5\n", "not a literal"),
        ("SAMPLE_INTERVAL = int('5')\n", "not a literal"),
        ("def f():\n    pass\n", "only NAME = <literal>"),
        ("SAMPLE_INTERVAL: int = 5\n", "only NAME = <literal>"),
        ("A = B = 5\n", "only NAME = <literal>"),
        ("MQTT_PORT = 1884\n", "cannot be overridden"),
        ("DHT22_PIN_ID = True\n", "must be int"),
        ("BATTERY_POWERED = 1\n", "must be bool"),
        ("SAMPLE_INTERVAL = 5\nSAMPLE_INTERVAL = 6\n", "assigned twice"),
        ("SAMPLE_INTERVAL = (\n", "syntax error"),
    ],
)
def test_rejected(devices_file, text, message):
    errors = check_devices.check(devices_file(text))
    assert len(errors) == 1
    assert message in errors[0]


def test_main_exit_status(devices_file, tmp_path):
    assert check_devices.main([str(devices_file("SAMPLE_INTERVAL = 10\n"))]) == 0
    assert check_devices.main([str(devices_file("import os\n"))]) == 1
    assert check_devices.main([str(tmp_path / "missing.py")]) == 0


def test_main_defaults_to_configs_devices():
    assert check_devices.main([]) == 0
    assert check_devices.DEVICES_DIR / "example.py" in check_devices._default_paths()
