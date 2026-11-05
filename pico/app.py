"""
Application: brings up the uplink and the sensors, then samples into storage.

Runs start and stop on cmd from the laptop only; outside a run the device
keeps watching the DHT22 for the alarms. Every record goes through emit:
stored first, then published as exactly the line the card got.

Boot: counters and the record builder, card, Wi-Fi, uplink, a short wait
for the first NTP sync, then info, retained, once per boot. tele follows
every TELE_INTERVAL_S, inside and outside runs. What the firmware has to
say goes through log instead of print; failures are err records.

Nothing that fails at boot stays failed: every cycle the loop gives the
Wi-Fi, the uplink and the card one short step back towards connected, each
with its own backoff, so a missing card or network costs no sample.

Importing this module boots the device; run() is the loop, started by the
supervisor. The watchdog starts with the loop. What escapes the loop is
reported, the run ended and the card closed before it goes on to the
supervisor, which resets the board.
"""

import gc
import time

import clock
import config
import log
import records
import version
import watchdog
from alarms import Alarms
from capture import Cycle
from config import BOOT_COUNTER_PATH, RUN_COUNTER_PATH
from counters import CounterError, FatalCounterError, FlashCounter
from datenspec_const import (
    F_DHT22,
    F_DS18B20,
    F_ID,
    F_K,
    F_SEQ,
    F_TCS3448,
    K_ALERT,
    K_ERR,
    K_INFO,
    K_RUN,
    K_TELE,
    LVL_DEBUG,
    LVL_INFO,
    LVL_WARN,
)
from drivers import dht22, ds18b20
from drivers.dht22 import DHT22
from drivers.ds18b20 import DS18B20
from drivers.leds import Leds, describe
from drivers.tcs3448 import TCS3448
from errors import ErrorReporter
from health import (
    Telemetry,
    ds18b20_rom,
    info_body,
    mem_free,
    reset_cause,
    sensors_group,
)
from net import wifi
from net.mqtt import MQTT_Handler
from net.ntp import NtpClient
from run_control import RunControl
from run_profile import Profile, profiles_info
from storage import Storage

# MicroPython-only; CPython's typeshed, which mypy reads for time, lacks them.
_ticks_ms = time.ticks_ms  # type: ignore[attr-defined]
_ticks_add = time.ticks_add  # type: ignore[attr-defined]
_ticks_diff = time.ticks_diff  # type: ignore[attr-defined]

print("awake\n")

# err.module for what the loop itself reports.
MODULE: str = "app"

# Records whose loss damages the evaluation; stored with flush.
_FLUSHED = (K_RUN, K_INFO, K_ERR)

# Longest sleep between two NTP polls while the loop waits. A reply read
# later than NTP_MAX_RTT_MS after its request is discarded, so the wait is
# cut into steps well below that.
_IDLE_STEP_MS = 10

# =====================================================================
# Sensors
# =====================================================================

temperature_bus = DS18B20()
security_sensor = DHT22()

# Each sensor's problem of the last cycle, so a lasting one is reported once
# rather than every sample.
_problems = {"ds18b20": None, "dht22": None, "tcs3448": None}


def _report(module: str, problem: str | None, code: int = 0) -> None:
    """
    Reports a sensor problem when it starts, not again while it lasts.

    The start is an err record; the end, a valid reading again, is logged,
    so the stream shows how long the sensor was gone.

    :param module: err.module, the sensor's name
    :param problem: err.reason of this cycle, None if the sensor is fine
    :param code: err.code, the OSError code behind the problem if any
    :return: None
    """
    if problem != _problems[module]:
        if problem is not None:
            reporter(module, problem, code, None)
        else:
            log.log(LVL_INFO, module, "reading again")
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
            # deinit() stops the state machines where they are, which may be
            # a steady light of the run before.
            _leds_off()
            leds.deinit()
        leds = Leds(pwm_hz=profile.pwm_hz)
        log.log(LVL_DEBUG, MODULE, "leds up", leds.info())
    cycle = Cycle(leds, spectral_sensor, profile, on_error=_capture_failed)
    log.log(
        LVL_DEBUG, MODULE, "profile " + profile.name, {"sequence": profile.sequence}
    )


def end_cycle() -> None:
    """
    Drops the cycle of a run that has ended and darkens its LEDs.

    A steady profile leaves a LED on between cycles, which must not outlast
    its run.

    :return: None
    """
    global cycle
    if cycle is not None:
        _leds_off()
        cycle = None


def _capture_failed(reason: str) -> None:
    """
    on_error of the capture cycle: one err record per aborted cycle.

    A cycle aborts on a LED gate without settle IRQ, a sensor that stops
    answering mid-capture, or one found reset since its configuration. The
    sensor's absence after that is reported by sample() through _report, so
    this is only the moment it happened.

    :param reason: What the cycle says failed
    :return: None
    """
    reporter("tcs3448", "capture: " + reason, 0, None)


def sample() -> tuple:
    """
    Runs one measurement cycle across every sensor.

    The conversion is started rather than awaited so the wait can carry other
    work later; at 12 bit it is 750 ms of otherwise idle time. An empty bus is
    rescanned here, which is what recovers a sensor that was absent at boot or
    lost its line in between. The spectral sensor is probed again the same
    way: a transient I2C failure marks it absent, and without this it would
    stay absent until the next boot.

    The record's up is taken where the captures start, with the ticks their
    dt counts from, so the data spec's "dt relative to up" holds.

    :return: The data record's m, and its up in ms since boot
    :rtype: tuple
    """
    if not temperature_bus.sensors:
        temperature_bus.scan()
    if not spectral_sensor.present:
        spectral_sensor.probe()
    _report("tcs3448", None if spectral_sensor.present else "TCS3448 not answering")

    # False on an empty or failing bus: then no conversion will ever be
    # ready, and waiting for one would never end.
    converted = temperature_bus.start_conversion()

    # Other sensors belong here, while the conversion runs.

    up_ms = clock.now_ms()
    spectral = cycle.run(_ticks_ms()) if cycle else None

    dht22_field = dht22.to_field(security_sensor.read())
    _report("dht22", security_sensor.problem, security_sensor.errno)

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
    _report("dht22", security_sensor.problem, security_sensor.errno)
    return dht22_field, up_ms


# =====================================================================
# Records, storage and uplink
# =====================================================================

# The NTP client exists before the builder, which takes its wall clock; it
# sends nothing until the loop services it with a link up.
reporter = ErrorReporter()
ntp = NtpClient(on_error=reporter)

# A boot value that could not be written to flash is still used: the boot
# must not fail for it, and the err record below says the value is not
# secured. One that cannot be read at all is fatal, see the supervisor.
_boot_failure: CounterError | None = None
try:
    _boot = FlashCounter(BOOT_COUNTER_PATH, critical=True).next()
except CounterError as e:
    if isinstance(e, FatalCounterError) or e.value is None:
        raise
    _boot, _boot_failure = e.value, e
records.init(config.DEVICE_ID, version.FW_VERSION, _boot, unix_s=ntp.unix_s)

# The reporter is attached before the mount, so a card that is missing at
# boot gets its err record (into the flash buffer) rather than a print the
# later identical failures are then deduplicated against.
store = Storage(on_error=reporter)
reporter.attach(store)
store.mount()


def _broker_for(wlan, net: dict) -> str | None:
    """
    The broker on a network just joined, or None if discovery found none.

    :param wlan: The connected station interface
    :param net: The network entry joined
    :return: Broker address, or None for MQTT_BROKER_DEFAULT
    """
    try:
        return wifi.resolve_broker(wlan, net)
    except wifi.WiFiError as e:
        reporter("wifi", str(e), 0, None)
        return None


def _joined(wlan, net: dict) -> None:
    """
    on_join of the link: points the uplink and NTP at the new network.

    The broker discovery can take seconds, so the watchdog is fed after
    it. The uplink then skips its backoff, which may have grown to minutes
    during the outage.

    :param wlan: The connected station interface
    :param net: The network entry joined
    :return: None
    """
    broker = _broker_for(wlan, net) or config.MQTT_BROKER_DEFAULT
    watchdog.feed()
    ntp.set_server(config.ntp_server_for(net))
    uplink.set_broker(broker)
    uplink.retry()


# A failed join leaves records going to the card only; the link keeps
# trying in the loop and, once it joins, brings up the uplink and NTP.
wlan = wifi.interface()
net: dict | None = None
broker: str | None = None
wifi_failure: str | None = None
try:
    wlan, net = wifi.connect(wlan=wlan)
    broker = _broker_for(wlan, net)
    ntp.set_server(config.ntp_server_for(net))
except wifi.WiFiError as e:
    wifi_failure = str(e)
link = wifi.Link(wlan, net, on_join=_joined, on_error=reporter)
link_up = link.up
uplink = MQTT_Handler(broker=broker, on_error=reporter, link_up=link_up)
reporter.attach(store, uplink)
if _boot_failure is not None:
    reporter(
        "counters",
        "boot counter not secured: " + _boot_failure.reason,
        _boot_failure.code,
        None,
    )


def emit(built: list) -> None:
    """
    Stores records, then publishes the line each was stored as.

    run, info and err are stored with flush. A record that could not be
    serialised has no line and is not published either.

    :param built: Records in the order they have to leave
    :return: None
    """
    for record in built:
        k = record[F_K]
        line = store.write_record(record, flush=k in _FLUSHED)
        if line is None:
            continue
        alarm_id = record[F_ID] if k == K_ALERT else None
        uplink.publish(k, line, alarm_id)


def idle(wait_ms: int, until=None) -> None:
    """
    Waits, keeping the NTP exchange going.

    :param wait_ms: Longest wait in ms; nothing but one service if <= 0
    :param until: Ends the wait early once it returns True, or None
    :return: None
    """
    deadline = _ticks_add(_ticks_ms(), max(wait_ms, 0))
    while True:
        watchdog.feed()
        if link_up():
            ntp.service()
        if until is not None and until():
            return
        left = _ticks_diff(deadline, _ticks_ms())
        if left <= 0:
            return
        time.sleep_ms(min(left, _IDLE_STEP_MS))  # type: ignore[attr-defined]


log.attach(emit)
uplink.connect()

# =====================================================================
# info, once per boot
# =====================================================================

# One answered read is what makes the DHT22 count as found. The loop's
# first read follows within its minimum interval and gets this one back.
security_sensor.read()

# A moment for the first sync, so info, and the boot's first records,
# carry ts. Without a reply the loop keeps asking.
if link_up():
    idle(config.NTP_TIMEOUT_MS, lambda: ntp.synced)

cause = reset_cause()
emit(
    [
        records.build(
            K_INFO,
            info_body(
                sensors_group(
                    bool(temperature_bus.sensors),
                    security_sensor.present,
                    spectral_sensor.present,
                ),
                ds18b20_rom(temperature_bus.sensors),
                # The LEDs are brought up per run; info shows the PWM of the
                # default profile, a run's own is in its start record.
                describe(Profile.load().pwm_hz),
                profiles_info(),
                store.info_sd(),
                cause,
            ),
        )
    ]
)

log.log(
    LVL_INFO, MODULE, "boot complete", {"reset_cause": cause, "mem_free": mem_free()}
)
if wifi_failure is not None:
    log.log(LVL_WARN, "wifi", wifi_failure)
if config.MQTT_ENABLED and not config.MQTT_PASSWORD:
    log.log(LVL_WARN, "mqtt", "no mqtt_password in secrets.json")
if len(temperature_bus.sensors) != 1:
    log.log(
        LVL_WARN,
        "ds18b20",
        "expected one DS18B20: check the data pin and the 4.7k pull-up",
        {"found": temperature_bus.sensors},
    )
if not spectral_sensor.present:
    log.log(LVL_WARN, "tcs3448", "did not answer: check the I2C wiring")

telemetry = Telemetry(store, uplink, ntp, wlan)


# =====================================================================
# Runs
# =====================================================================

control = RunControl(FlashCounter(RUN_COUNTER_PATH), on_error=reporter)
alarms = Alarms()


def take_cmds() -> None:
    """
    Keeps the links alive and acts on every cmd received since last time.

    Wi-Fi first, so a join in this cycle lets the uplink connect in the
    same one; the card's remount is tried here too, before the cycle's
    records are written.

    :return: None
    """
    link.service()
    store.reconnect()
    watchdog.feed()
    uplink.reconnect()
    uplink.service()
    store.uplink_status = uplink.connected
    cmd = uplink.take_cmd()
    while cmd is not None:
        emit(control.handle(cmd))
        cmd = uplink.take_cmd()


def measure(profile) -> dict:
    """
    One cycle inside a run: the data record, then the alerts it raises.

    :param profile: The run's profile
    :return: The data record's m
    :rtype: dict
    """
    if cycle is None or cycle.profile is not profile:
        start_cycle(profile)
    m, up_ms = sample()
    record = control.data(m, up_ms)
    emit([record])
    # The alerts follow the data record they refer to.
    emit(alarms.check(m[F_DHT22], record[F_SEQ], up_ms))
    return m


def abort(e: Exception) -> None:
    """
    Ends the run a failed cycle cannot carry on, with reason error.

    The error is reported first, so its err record precedes the run end it
    caused. The LEDs go dark and the cycle is dropped, so the next run sets
    both up again from its own profile.

    :param e: What the cycle raised
    :return: None
    """
    global cycle
    reporter(MODULE, "sample: " + repr(e), _errno(e), None)
    emit(control.fail())
    _leds_off()
    cycle = None


def _errno(e: BaseException) -> int:
    """err.code for an exception: its errno if it is an OSError, else 0."""
    return e.args[0] if isinstance(e, OSError) and e.args else 0


def _leds_off() -> None:
    """Darkens the LEDs if they were brought up, ignoring a failing driver."""
    if leds is not None:
        try:
            leds.off()
        except OSError:
            pass


def shutdown(e: BaseException) -> None:
    """
    Leaves the run, the LEDs and the card safe for the reset that follows.

    A failure is reported first, then the run it ends; Ctrl-C ends nothing,
    so a run interrupted in development has no end record. Every step runs
    whatever the one before raised: with the heap exhausted the records may
    not get out, but the card is still closed.

    :param e: What escaped the loop
    :return: None
    """
    steps = [_leds_off, store.unmount]
    if isinstance(e, Exception):
        steps.insert(0, lambda: reporter(MODULE, "loop: " + repr(e), _errno(e), None))
        steps.insert(1, lambda: emit(control.fail()))
    for step in steps:
        try:
            step()
        except Exception:  # noqa: BLE001, S110 - the next step still has to run
            pass


def run() -> None:
    """
    The loop: never returns, unless something escapes it.

    Inside a run it measures on the run's profile, outside one it keeps
    reading the DHT22 at the device's interval, so the alarms are watched
    whether or not a run is active. cmds are taken at the start of every
    cycle, so a run started or stopped by one takes effect in the same
    cycle. The profile is read once per cycle: a run that ended and a new
    one that started between two cycles brings its own interval and
    captures.

    The watchdog is fed at the start of every cycle, after the uplink had
    its turn and throughout the wait, so no single step may block longer
    than config.WATCHDOG_MS.

    :return: None
    :raises BaseException: Whatever escaped the loop, after shutdown()
    """
    if watchdog.start(config.WATCHDOG_MS):
        log.log(LVL_INFO, MODULE, "watchdog on", {"timeout_ms": config.WATCHDOG_MS})
    try:
        while True:
            began = _ticks_ms()
            watchdog.feed()
            take_cmds()
            watchdog.feed()
            profile = control.profile
            if profile is not None:
                try:
                    measure(profile)
                except Exception as e:  # noqa: BLE001 - any failure ends the run
                    abort(e)
                interval_ms = profile.sample_interval_ms
            else:
                end_cycle()
                dht22_field, up_ms = watch()
                emit(alarms.check(dht22_field, None, up_ms))
                interval_ms = config.SAMPLE_INTERVAL * 1000
            emit(control.tick())
            if telemetry.due():
                emit([records.build(K_TELE, telemetry.body())])
            # Collected while nothing is timed, so a collection never lands
            # inside a capture; the wait below absorbs the few ms it takes.
            gc.collect()
            idle(interval_ms - _ticks_diff(_ticks_ms(), began))
    except BaseException as e:
        shutdown(e)
        raise
