"""Application: brings up the uplink and the sensors, then samples into storage."""

import time

import dht
import machine

import config
import records
import version

# from net import wifi
from capture import Cycle
from config import BOOT_COUNTER_PATH, DHT22_PIN_ID, RUN_COUNTER_PATH
from counters import FlashCounter
from datenspec_const import F_DHT22, F_DS18B20, F_RH, F_T, F_TCS3448
from drivers.ds18b20 import DS18B20, to_field
from drivers.leds import Leds
from drivers.tcs3448 import TCS3448
from run_control import RunControl
# from storage import Storage

# MicroPython-only; CPython's typeshed, which mypy reads for time, lacks them.
_ticks_ms = time.ticks_ms  # type: ignore[attr-defined]
_ticks_diff = time.ticks_diff  # type: ignore[attr-defined]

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

# The DS18B20 problem of the last cycle, so a lasting one is reported once
# rather than every sample.
_ds18b20_problem = None

# =====================================================================
# Spectral captures
# =====================================================================

# The run's profile decides the captures and the interval, so the LEDs and
# the cycle are set up per run, see start_cycle; nothing is lit before the
# first run starts.
leds = None
spectral_sensor = TCS3448()
cycle = None


def start_cycle(profile) -> None:
    """
    Builds the capture cycle of a run from its profile.

    The PWM frequency is part of the profile, and the LED driver takes it at
    construction, so a run with another one brings the driver up again.

    :param profile: The run's profile
    :return: None
    """
    global leds, cycle
    if leds is None or leds.pwm_hz != profile.pwm_hz:
        if leds is not None:
            leds.deinit()
        leds = Leds(pwm_hz=profile.pwm_hz)
        print(leds.info())
    cycle = Cycle(leds, spectral_sensor, profile)
    print(f"profile {profile.name}: {profile.sequence}")


if not spectral_sensor.present:
    print("TCS3448 did not answer: check the I2C wiring")


def sample() -> dict:
    """
    Runs one measurement cycle across every sensor.

    The conversion is started rather than awaited so the wait can carry other
    work later; at 12 bit it is 750 ms of otherwise idle time. An empty bus is
    rescanned here, which is what recovers a sensor that was absent at boot or
    lost its line in between.

    :return: The data record's m
    :rtype: dict
    """
    global _ds18b20_problem

    if not temperature_bus.sensors:
        temperature_bus.scan()

    # False on an empty or failing bus: then no conversion will ever be
    # ready, and waiting for one would never end.
    converted = temperature_bus.start_conversion()

    # Other sensors belong here, while the conversion runs.

    spectral = cycle.run() if cycle else None

    try:
        security_sensor.measure()
        dht22 = {
            F_T: security_sensor.temperature(),
            F_RH: security_sensor.humidity() / 100,
        }
    except OSError as e:
        print("Security Sensor read error: ", e)
        dht22 = None

    if converted:
        while not temperature_bus.ready():
            time.sleep_ms(10)

    ds18b20, problem = to_field(temperature_bus.read() if converted else {})
    if problem != _ds18b20_problem:
        if problem is not None:
            # Becomes on_error("ds18b20", ...) once the ErrorReporter is wired in.
            print("DS18B20:", problem)
        _ds18b20_problem = problem

    return {
        F_DS18B20: ds18b20,
        F_DHT22: dht22,
        F_TCS3448: spectral,
    }


# =====================================================================
# Runs
# =====================================================================

records.init(
    config.DEVICE_ID,
    version.FW_VERSION,
    FlashCounter(BOOT_COUNTER_PATH, critical=True).next(),
)
control = RunControl(FlashCounter(RUN_COUNTER_PATH))


def emit(built: list) -> None:
    """
    Hands records on; printed until storage and the uplink are wired in.

    :param built: Records from RunControl, in the order they have to leave
    :return: None
    """
    for record in built:
        print(record)


# Without the uplink no cmd can arrive, so the device starts its own run with
# the default profile. Received cmds go to control.handle once it is wired in;
# a run started by one is picked up the same way below.
emit(control.start())

# The profile is read once per cycle: a run that ended and a new one that
# started between two cycles brings its own interval and captures.
while control.profile is not None:
    profile = control.profile
    if cycle is None or cycle.profile is not profile:
        start_cycle(profile)
    began = _ticks_ms()
    emit([control.data(sample())])
    emit(control.tick())
    wait_ms = profile.sample_interval_ms - _ticks_diff(_ticks_ms(), began)
    if control.profile is not None and wait_ms > 0:
        time.sleep_ms(wait_ms)  # type: ignore[attr-defined]
