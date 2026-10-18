"""Entry point: brings up the uplink and the sensors, then samples into storage."""

import time

import dht
import machine

import config
#import wifi_helper
from config import DHT22_PIN_ID, LED_SETTLE_MS
from ds18b20_driver import DS18B20
from led_driver import PROG as LED_PROG
from led_driver import LedGate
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

# NIR LED test. The gate pulses it with the capture timing every cycle, so
# the record shows whether the settle IRQ comes back from the PIO.
nir_led = LedGate()
print(f"NIR LED gate on GP{nir_led.pin_id}, program {LED_PROG} at {nir_led.hz} Hz")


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

    nir_led.pulse()
    nir_settled = nir_led.wait_settled(LED_SETTLE_MS + 50)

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
        "nir_led": {"pulses": nir_led.pulses, "settled": nir_settled},
    }

for i in range (40):
    time.sleep(2)
    print(sample())
