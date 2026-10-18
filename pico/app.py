"""Application: brings up the uplink and the sensors, then samples into storage."""

import time

import dht
import machine

import config
#from net import wifi
from config import DHT22_PIN_ID
from drivers.ds18b20 import DS18B20
#from storage import Storage

print("awake\n")

# =====================================================================
# Sensors
# =====================================================================

temperature_bus = DS18B20()
security_sensor = dht.DHT22(machine.Pin(DHT22_PIN_ID))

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

    try:
        security_sensor.measure()
        dht22_temperature = security_sensor.temperature()
    except OSError as e:
        print("Security Sensor read error: ", e)
        dht22_temperature = None

    while not temperature_bus.ready():
        time.sleep_ms(10)

    return {
        "ts": time.time(),
        "lvl": "data",
        "ds18b20": temperature_bus.read(),
        "dht22": dht22_temperature,
    }

for i in range (40):
    time.sleep(2)
    print(sample())
