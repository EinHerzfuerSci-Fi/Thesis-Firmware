"""Entry point: brings up the uplink and the sensors, then samples into storage."""

import time

import config
import wifi_helper
from ds18b20_driver import DS18B20
from storage import Storage

print("awake\n")
# =====================================================================
# WLAN Setup
# =====================================================================

wlan, net = wifi_helper.connect()
broker = wifi_helper.resolve_broker(wlan, net)

if wlan.isconnected():
    print(f"joined {net['ssid']} as {wlan.ifconfig()[0]}, broker {broker}")
else:
    print("WiFi connection failed")

# =====================================================================
# Sensors
# =====================================================================

temperature_bus = DS18B20()

if temperature_bus.sensors:
    print(f"DS18B20 on the bus: {temperature_bus.sensors}")
else:
    print("no DS18B20 found: check the data pin and the 4.7k pull-up")


def sample() -> dict:
    """
    Runs one measurement cycle across every sensor and builds its record.

    The conversion is started rather than awaited so the wait can carry other
    work later; at 12 bit it is 750 ms of otherwise idle time. An empty bus is
    rescanned here, which is what recovers a sensor that was absent at boot or
    lost its line in between.

    :return: One log record for this cycle
    :rtype: dict
    """
    if not temperature_bus.sensors:
        temperature_bus.scan()

    temperature_bus.start_conversion()

    # Other sensors belong here, while the conversion runs.

    while not temperature_bus.ready():
        time.sleep_ms(10)

    return {
        "ts": time.time(),
        "lvl": "data",
        "ds18b20": temperature_bus.read(),
    }

