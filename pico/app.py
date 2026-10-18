"""Application: brings up the uplink and the sensors, then samples into storage."""

import time

import clock
import config
import records
import version

# from net import wifi
from alarms import Alarms
from capture import Cycle
from config import BOOT_COUNTER_PATH, RUN_COUNTER_PATH
from counters import FlashCounter
from datenspec_const import F_DHT22, F_DS18B20, F_SEQ, F_TCS3448
from drivers import dht22, ds18b20
from drivers.dht22 import DHT22
from drivers.ds18b20 import DS18B20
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


def sample() -> tuple:
    """
    Runs one measurement cycle across every sensor.

    The conversion is started rather than awaited so the wait can carry other
    work later; at 12 bit it is 750 ms of otherwise idle time. An empty bus is
    rescanned here, which is what recovers a sensor that was absent at boot or
    lost its line in between.

    The record's up is taken where the captures start, with the ticks their
    dt counts from, so the data spec's "dt relative to up" holds.

    :return: The data record's m, and its up in ms since boot
    :rtype: tuple
    """
    if not temperature_bus.sensors:
        temperature_bus.scan()

    # False on an empty or failing bus: then no conversion will ever be
    # ready, and waiting for one would never end.
    converted = temperature_bus.start_conversion()

    # Other sensors belong here, while the conversion runs.

    up_ms = clock.now_ms()
    spectral = cycle.run(_ticks_ms()) if cycle else None

    dht22_field = dht22.to_field(security_sensor.read())
    _report("dht22", security_sensor.problem)

    if converted:
        while not temperature_bus.ready():
            time.sleep_ms(10)

    readings = temperature_bus.read() if converted else {}
    ds18b20_field, problem = ds18b20.to_field(readings)
    _report("ds18b20", problem)

    m = {
        F_DS18B20: ds18b20_field,
        F_DHT22: dht22_field,
        F_TCS3448: spectral,
    }
    return m, up_ms


def watch() -> tuple:
    """
    Reads the DHT22 alone, for the alarms outside a run.

    :return: m.dht22 of the reading, and its time in ms since boot
    :rtype: tuple
    """
    up_ms = clock.now_ms()
    dht22_field = dht22.to_field(security_sensor.read())
    _report("dht22", security_sensor.problem)
    return dht22_field, up_ms


# =====================================================================
# Runs
# =====================================================================

records.init(
    config.DEVICE_ID,
    version.FW_VERSION,
    FlashCounter(BOOT_COUNTER_PATH, critical=True).next(),
)
control = RunControl(FlashCounter(RUN_COUNTER_PATH))
alarms = Alarms()


def emit(built: list) -> None:
    """
    Hands records on; printed until storage and the uplink are wired in.

    :param built: Records in the order they have to leave
    :return: None
    """
    for record in built:
        print(record)


# Without the uplink no cmd can arrive, so the device starts its own run with
# the default profile. Received cmds go to control.handle once it is wired in;
# a run started by one is picked up the same way below.
emit(control.start())

# The loop never ends: inside a run it measures on the run's profile, outside
# one it keeps reading the DHT22 at the device's interval, so the alarms are
# watched whether or not a run is active. The profile is read once per cycle:
# a run that ended and a new one that started between two cycles brings its
# own interval and captures.
while True:
    profile = control.profile
    began = _ticks_ms()
    if profile is not None:
        if cycle is None or cycle.profile is not profile:
            start_cycle(profile)
        m, up_ms = sample()
        record = control.data(m, up_ms)
        emit([record])
        # The alerts follow the data record they refer to.
        emit(alarms.check(m[F_DHT22], record[F_SEQ], up_ms))
        interval_ms = profile.sample_interval_ms
    else:
        dht22_field, up_ms = watch()
        emit(alarms.check(dht22_field, None, up_ms))
        interval_ms = config.SAMPLE_INTERVAL * 1000
    emit(control.tick())
    wait_ms = interval_ms - _ticks_diff(_ticks_ms(), began)
    if wait_ms > 0:
        time.sleep_ms(wait_ms)  # type: ignore[attr-defined]
