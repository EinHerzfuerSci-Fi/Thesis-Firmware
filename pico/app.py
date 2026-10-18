"""Application: brings up the uplink and the sensors, then samples into storage."""

import time

import config
#from net import wifi
from capture import Cycle
from config import LED_PWM_HZ
from drivers import dht22, ds18b20
from drivers.dht22 import DHT22
from drivers.ds18b20 import DS18B20
from drivers.leds import Leds
from drivers.tcs3448 import TCS3448
from run_profile import Profile, ProfileError
#from storage import Storage

print("awake\n")

# =====================================================================
# Sensors
# =====================================================================

temperature_bus = DS18B20()
security_sensor = DHT22()

if temperature_bus.sensors:
    print(f"DS18B20 on the bus: {temperature_bus.sensors}")
else:
    print("no DS18B20 found: check the data pin and the 4.7k pull-up")

# Each sensor's problem of the last cycle, so a lasting one is reported once
# rather than every sample.
_problems = {"ds18b20": None, "dht22": None}


def _report(module: str, problem: str | None) -> None:
    """
    Reports a sensor problem when it starts, not again while it lasts.

    :param module: err.module, the sensor's name
    :param problem: err.reason of this cycle, None if the sensor is fine
    :return: None
    """
    if problem != _problems[module]:
        if problem is not None:
            # Becomes on_error(module, ...) once the ErrorReporter is wired in.
            print("{}: {}".format(module, problem))
        _problems[module] = problem


# =====================================================================
# Spectral captures
# =====================================================================

# The profile decides the captures; without a valid one there are none, and
# the record carries the sensor as not responding rather than a guess.
try:
    profile = Profile.load()
    print(f"profile {profile.name}: {profile.sequence}")
except ProfileError as e:
    print("profile rejected:", e)
    profile = None

leds = Leds(pwm_hz=profile.pwm_hz if profile else LED_PWM_HZ)
spectral_sensor = TCS3448()
cycle = Cycle(leds, spectral_sensor, profile) if profile else None

print(leds.info())
if not spectral_sensor.present:
    print("TCS3448 did not answer: check the I2C wiring")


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

    # False on an empty or failing bus: then no conversion will ever be
    # ready, and waiting for one would never end.
    converted = temperature_bus.start_conversion()

    # Other sensors belong here, while the conversion runs.

    spectral = cycle.run() if cycle else None

    dht22_field = dht22.to_field(security_sensor.read())
    _report("dht22", security_sensor.problem)

    if converted:
        while not temperature_bus.ready():
            time.sleep_ms(10)

    readings = temperature_bus.read() if converted else {}
    ds18b20_field, problem = ds18b20.to_field(readings)
    _report("ds18b20", problem)

    return {
        "ts": time.time(),
        "lvl": "data",
        "ds18b20": ds18b20_field,
        "dht22": dht22_field,
        "tcs3448": spectral,
    }

for i in range (40):
    time.sleep(2)
    print(sample())
