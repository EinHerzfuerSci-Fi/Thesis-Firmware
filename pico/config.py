"""
Configuration of the firmware on the Raspberry Pi Pico 2 W.

Three sources, read once at import:

- this file, frozen into the image: every default, and everything that is
  the same on every device;
- /secrets.json on the device filesystem: Wi-Fi networks, the MQTT
  password and the server addresses, never versioned;
- /devices.py on the device filesystem: the per-device overrides, only
  for names read through _device() below.

No secrets in here: this file is versioned. Values that differ between
devices are not edited here either, but set in configs/devices/<name>.py.

Pins are GPIO numbers (the GPxx on the pinout), not physical pin numbers.
"""

import json
import sys

import ubinascii  # type: ignore[import-not-found]
from machine import unique_id

# =====================================================================
# Secrets: loaded from secrets.json at runtime
# =====================================================================

# For expected format see configs/secrets_example.json. Keys:
#   wifi           known networks, each {ssid, password} and optionally
#                  broker (null: discover it on the subnet), ntp, ifconfig
#   mqtt_broker    broker for a network entry without one
#   mqtt_password  the device's MQTT password; the user name is DEVICE_ID
#   ntp_server     NTP server for a network entry without one
#   device_name    display name, defaults to pie-pico-<last 8 ID digits>

SECRETS_FILE = "secrets.json"


def load_secrets(file: str = SECRETS_FILE) -> dict:
    """
    Reads the secrets file.

    A missing or unreadable file is not fatal: the device then boots without
    Wi-Fi and stores on the card only, which the boot log says.

    :param file: Path of the secrets file on the device
    :return: The secrets, or an empty dict if the file could not be read
    :rtype: dict
    """
    try:
        with open(file) as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        print(f"Error loading secrets file: {e}")
        return {}


_secrets = load_secrets()

# =====================================================================
# Device overrides: loaded from devices.py at runtime
# =====================================================================

# This file is frozen into the firmware image and covered by its hash;
# devices.py stays on the filesystem and is not. To keep the hash meaningful,
# devices.py holds literal assignments only (see configs/devices/example.py),
# which tools/check_devices.py enforces before it goes onto a device. Only values
# read through _device() below can be overridden; every other name in it is
# ignored. Without the file every default applies.

try:
    import devices as _devices  # type: ignore[import-not-found]
except ImportError:
    _devices = None


def _device(name: str, default):
    """
    Returns the value devices.py sets for a name, or the default.

    :param name: Name of the constant, as assigned in devices.py
    :param default: Value used when devices.py is absent or omits the name
    :return: The value that applies on this device
    """
    return getattr(_devices, name, default)


# =====================================================================
# Power management
# =====================================================================

# Battery deployment. In v1.0.0 this only switches the Wi-Fi to its power
# save mode (WIFI_POWER_MANAGEMENT below); there is no lightsleep.
BATTERY_POWERED = _device("BATTERY_POWERED", False)


# =====================================================================
# Watchdog
# =====================================================================

# Hardware watchdog timeout in ms, started with the loop (see watchdog.py).
# 1000 to 8388 on the rp2 port. It has to outlast the longest single step
# between two feeds: an MQTT connect that runs into MQTT_SOCKET_TIMEOUT, the
# broker discovery after a Wi-Fi join (about 4 s, the watchdog is fed after
# it), or a capture cycle with every LED at its LED_MAX_ON_MS. 0 switches it off;
# set that in devices.py for a development board, because a watchdog that
# runs cannot be stopped and resets the board under the REPL after Ctrl-C.
WATCHDOG_MS = _device("WATCHDOG_MS", 8000)


# =====================================================================
# Wi-Fi
# =====================================================================


def _load_known_networks(secrets: dict) -> list:
    """
    The known networks from the secrets, in their declared order.

    :param secrets: The loaded secrets
    :return: Network entries, empty if the file has none
    :rtype: list
    """
    networks = secrets.get("wifi")
    if networks:
        return list(networks)
    print("WARNING: No WiFi networks could be loaded from file.")
    return []


# Known networks; the Pico 2 W joins one at a time. At boot the visible ones
# are tried strongest first (net.wifi.connect scans); in the loop the one
# last joined comes first and the rest follow in declared order, without a
# scan, which would block for seconds.
WIFI_NETWORKS = _load_known_networks(_secrets)

# Seconds one network gets to hand out an address before the next is tried.
WIFI_CONNECT_TIMEOUT = 20
# Seconds between two rounds of attempts in the loop (see net.wifi.Link),
# doubling after every round that joins no network, up to the maximum.
WIFI_CONNECT_RETRY_DELAY = 10
WIFI_RECONNECT_MAX_SECONDS = 300
# Seconds a lost link is left to the driver, which often rejoins the same
# access point by itself, before the loop starts joining again.
WIFI_LINK_GRACE_S = 10
# Seconds to settle after cycling the interface between two SSIDs; only in
# the blocking join at boot, the loop does not cycle the interface.
WIFI_INTERFACE_RESET_DELAY = 1

# Regulatory domain of the radio: channels and transmit power allowed here.
WIFI_COUNTRY = _device("WIFI_COUNTRY", "DE")  # Germany

# Power save mode of the radio, a name on network.WLAN. PM_NONE keeps it
# awake, so a cmd or a PUBACK is not held up by the radio's sleep interval.
WIFI_POWER_MANAGEMENT = "PM_POWERSAVE" if BATTERY_POWERED else "PM_NONE"

# =====================================================================
# Networking
# =====================================================================


# The chip's unique ID as 16 lowercase hex digits: the Datenspec's dev, the
# {device_id} in every topic and the MQTT client ID. The RP2350 returns 8 bytes.
DEVICE_ID = ubinascii.hexlify(unique_id()).decode("utf-8")


def _get_default_device_name() -> str:
    """
    Generates a unique device name based on the microcontroller's unique ID.

    Combines a fixed prefix with the last eight characters of the device's unique
    identifier to create a unique, human-readable device name.

    :return: A string representing the unique device name
    :rtype: str
    """
    return f"pie-pico-{DEVICE_ID[-8:]}"


# Display name only, for info.sys.device_name and the network. Can be overridden
# in secrets.json. Never used to address the device: that is DEVICE_ID.
DEVICE_NAME = _secrets.get("device_name") or _get_default_device_name()

# Master switch for the MQTT uplink. When False the device never connects to a
# broker and never publishes, so the SD card is the only copy of the data and
# the offline flush policy below applies at all times.
MQTT_ENABLED = _device("MQTT_ENABLED", True)

# Broker for a network entry without "broker". Give an IP address: a host
# name goes through getaddrinfo, which has no timeout.
MQTT_BROKER_DEFAULT = _secrets.get("mqtt_broker") or "192.168.0.118"

# Broker discovery for a network entry whose broker is null, meant for the
# iPhone hotspot: the laptop's address there depends on DHCP join order. With
# discovery off such an entry falls back to MQTT_BROKER_DEFAULT.
MQTT_BROKER_DISCOVERY = _device("MQTT_BROKER_DISCOVERY", True)

# Hosts probed from .2 upwards. The hotspot hands out a /28, which leaves .2
# to .14 for clients, so 13 covers it.
MQTT_BROKER_PROBE_HOSTS = 13

# Seconds a probe waits for the TCP connect. On the local link an open port
# answers within a few ms, so this bounds a full scan to about 4 s.
MQTT_BROKER_PROBE_TIMEOUT = 0.3

MQTT_PORT = 1883

# The client ID and the user name are both DEVICE_ID: unique per broker by
# construction, and the broker ACL can bind each user to its own
# thesis/{device_id}/. Only the password comes from secrets.json.
MQTT_PASSWORD = _secrets.get("mqtt_password", "")

# Seconds the broker waits for a packet before it drops the session and
# publishes the last will ("offline" on thesis/{device_id}/status).
MQTT_KEEPALIVE = 60


def broker_for(net: dict) -> str:
    """
    Returns the broker address configured for a given network entry.

    :param net: Network dictionary as returned by the Wi-Fi connection helper
    :return: Broker address, or an empty string when discovery should run
    :rtype: str
    """
    if "broker" not in net:
        return MQTT_BROKER_DEFAULT
    return net["broker"] or ""


# Topics, QoS and retain flags are not configured here: they come from
# datenspec_const (T_*, QOS_*, RETAIN_*), filled with DEVICE_ID, so the device
# can never drift from the spec the pipeline reads with.

# Seconds before a socket operation gives up: the TCP connect, the CONNACK and
# every receive after it. Without this a broker that goes silent without
# closing the connection hangs a QoS 1 publish forever, waiting for a PUBACK
# that is not coming. Kept at 5 s although a stalled broker then costs one full
# sample cycle, once per outage.
MQTT_SOCKET_TIMEOUT = 5

# Total bytes of received commands waiting for the run logic. A cmd is about
# 200 B, so this holds two; the laptop sends one at a time and waits for the
# ack. A single message above this is discarded unread and never allocated.
MQTT_CMD_QUEUE_BYTES = 512

# Upper bound on messages fetched per service() call, so a flood of incoming
# messages cannot hold up the sample cycle.
MQTT_RX_PER_CYCLE = 4

# After an idle ping, something has to arrive within this time (PINGRESP,
# PUBACK or a cmd), or the connection counts as dead. MQTT 3.1.1 3.1.2.10 asks
# a client to close the connection when no PINGRESP comes back in reasonable
# time; umqtt.simple sends pings but never checks for the answer.
MQTT_PING_RESPONSE_MS = 10_000

# Reconnect backoff. Doubles from the minimum up to the maximum, so a broker
# that is down for hours is probed every few minutes rather than every few
# seconds, and one that blipped is back within the sample interval.
MQTT_RECONNECT_MIN_SECONDS = 5
MQTT_RECONNECT_MAX_SECONDS = 300

# Fraction of MQTT_KEEPALIVE after which an idle connection sends a ping. The
# client does not do this on its own: keepalive is only the promise made to the
# broker, and a sampler that goes quiet longer than that gets disconnected.
MQTT_PING_MARGIN = 0.5

# =====================================================================
# Alerts
# =====================================================================

# Thresholds on the DHT22, the alert's src (see alarms.py); watched inside
# and outside runs. Humidity is a fraction like m.dht22.rh: 1.0 is 100 %.
ALERT_HUMIDITY_HIGH = _device("ALERT_HUMIDITY_HIGH", 0.85)  # fraction
ALERT_TEMPERATURE_HIGH = _device("ALERT_TEMPERATURE_HIGH", 42.0)  # °C
ALERT_TEMPERATURE_LOW = _device("ALERT_TEMPERATURE_LOW", 2.0)  # °C

# How far a value has to move back past its threshold before a raised alarm
# clears, so a reading that hovers at the threshold does not raise and clear
# on every sample. Same unit as the threshold.
ALERT_TEMPERATURE_HYSTERESIS = _device("ALERT_TEMPERATURE_HYSTERESIS", 1.0)  # °C
ALERT_HUMIDITY_HYSTERESIS = _device("ALERT_HUMIDITY_HYSTERESIS", 0.03)  # fraction

# Severity per alarm, the data spec's sev: frost is what harms the plants.
ALERT_SEVERITY = {"temp_high": "warn", "temp_low": "crit", "humidity_high": "warn"}

# =====================================================================
# Sampling and runs
# =====================================================================

# Seconds between two cycles outside a run, where only the DHT22 is read for
# the alerts, and the default for a profile without sample_interval_s. A
# run's own interval is in its profile and its start record's cfg.
SAMPLE_INTERVAL = _device("SAMPLE_INTERVAL", 5)  # Seconds

# Duration of a run whose start command has dur null, and of
# RunControl.start() without one. None runs until a stop command ends it.
RUN_DUR_DEFAULT = None  # Seconds

# cmd IDs whose ack is kept, so a cmd the broker delivers again (QoS 1) is
# answered with the same ack instead of running twice. The laptop sends one
# cmd at a time, so a redelivery never lags far behind.
RUN_CMD_IDS_KEPT = 8

# =====================================================================
# Telemetry
# =====================================================================

# Seconds between two tele records, inside and outside runs. The data spec
# calls tele a snapshot of about 60 s; at a 5 s sample interval it lands on
# every twelfth cycle, a little later when a cycle overruns.
TELE_INTERVAL_S = 60

# =====================================================================
# Sensors GPIO
# =====================================================================

# DHT22

DHT22_PIN_ID = _device("DHT22_PIN_ID", 21)

# The sensor needs 2 s between two reads; asked sooner it fails the checksum
# or hands back the previous telegram. A property of the part, not of a device.
DHT22_MIN_INTERVAL_MS = 2000

# DS18B20

# 1-Wire data line. Needs an external 4.7 kOhm pull-up to 3V3; the internal
# pull-up of the RP2350 is far too weak for the bus.
DS18B20_PIN_ID = _device("DS18B20_PIN_ID", 0)

# Conversion resolution in bits. Fewer bits mean a shorter conversion and a
# coarser step: 9 bit is 0.5 °C, 12 bit is 0.0625 °C. The sensor keeps this in
# its volatile scratchpad only, so the driver rewrites it on every boot.
DS18B20_RESOLUTION_BITS = 12

# Worst-case conversion time per resolution, straight from the datasheet.
DS18B20_CONVERSION_MS = {9: 94, 10: 188, 11: 375, 12: 750}

# A DS18B20 whose conversion never ran still reads back its power-on default of
# exactly 85 °C. Treated as a failed reading rather than as a measurement.
DS18B20_POWER_ON_VALUE = 85.0

# TCS3448

# Spectral sensor on I2C. The module carries its own bus pull-ups, so only the
# four lines GND, VCC, SCL, SDA are wired, plus INT where it is used. I2C0
# puts SDA on GP4 and SCL on GP5; the pair is fixed by the hardware, an
# arbitrary pin cannot be used.
TCS3448_I2C_ID = _device("TCS3448_I2C_ID", 0)
TCS3448_PIN_SDA = _device("TCS3448_PIN_SDA", 4)
TCS3448_PIN_SCL = _device("TCS3448_PIN_SCL", 5)

# The chip's INT pin, if wired: open drain, active low, pulled up by the
# Pico's internal pull-up (the chip's digital pins take up to 3.6 V). With it
# the capture waits for the chip's own data-ready edge instead of sleeping
# the nominal exposure and polling. None leaves the capture polling; the
# module must break the pin out for this to be an option.
TCS3448_PIN_INT = _device("TCS3448_PIN_INT", None)
TCS3448_I2C_FREQ_HZ = 100_000
TCS3448_I2C_ADDRESS = 0x59

# Integration time is (ADC_TIME + 1) * (ADC_STEP + 1) * 2.78 us, so 30 * 600
# steps give roughly 50 ms per measurement and a full scale of 18000 counts.
TCS3448_ADC_TIME = 29
TCS3448_ADC_STEP = 599

# Analog gain as the driver's GAIN_X* index: 5 is x16. Set at boot and
# reported in info; every capture then sets its own gain from the run's
# gain control (gain.py), which is what data carries per capture.
TCS3448_ALS_GAIN = 5

# The gain stages a regulated run may choose from: 16x, 64x and 128x. Kept to
# three, because every stage a run uses needs its own per-channel gain
# correction (the datasheet's gain ratios scatter by up to 25 % below 16x and
# above 256x; ams AN001051 recommends correcting regulated gains), and three
# calibrated stages are what the thesis compares the strategies on.
TCS3448_GAIN_STAGES = (5, 7, 8)

# The window of the ams auto-gain (AN001051): a reading whose highest channel
# lies between these fractions of full scale keeps its gain; outside it the
# gain is recalculated towards the upper bound.
TCS3448_GAIN_WINDOW = (0.50, 0.90)

# Target for the gain the dark prediction picks: the highest stage whose
# predicted peak stays below this fraction of full scale. Lower than the ams
# bound, as a prediction carries the light's change since the last cycle.
TCS3448_GAIN_PREDICT_TARGET = 0.80

# Channel sequencing. Only the 18 channel mode fills every register the CCT and
# lux calculation reads; in the 6 and 12 channel modes the unfilled channels
# stay zero and the colour result is silently wrong.
TCS3448_SMUX_MODE = 3

# Integration cycles the sensor runs per measurement in each SMUX mode: six
# channels per cycle, so the 18 channel mode exposes three times as long as
# the integration time says. This is the time a LED has to stay on.
TCS3448_SMUX_CYCLES = {0: 1, 2: 2, 3: 3}

# =====================================================================
# Illumination LEDs
# =====================================================================

# IDs are the data spec's: nir, blue, vis. One PIO state machine per LED, all
# on PIO0, which is free on the Pico 2 W: the wireless driver claims from the
# highest PIO block downwards and lands on PIO2. The pins only carry a logic
# level; behind them sit a low-side MOSFET with series resistor for the 5 mm
# LEDs and a constant current driver with PWM input for the 3 W one. The pads
# are switched to 12 mA drive, so the NIR LED can also hang on its pin
# directly with 150 Ohm in series while the transistor stage is not built.
LED_PIN_ID = {
    "nir": _device("LED_NIR_PIN_ID", 16),
    "blue": _device("LED_BLUE_PIN_ID", 15),
    "vis": _device("LED_VIS_PIN_ID", 18),
}
LED_SM_ID = {"nir": 0, "blue": 1, "vis": 2}

# Peak wavelength for the info record. The spec requires None for the
# broadband vis LED. blue is None until its datasheet is at hand.
LED_PEAK_NM = {"nir": 860, "blue": None, "vis": None}

# State machine clock and PWM. A PWM period is pio_hz / pwm_hz cycles of the
# gate program, so 10 MHz and 10 kHz give 1000 steps of duty. The PWM
# frequency has to divide the clock, be a multiple of 1000 so milliseconds
# convert to whole periods, and be one the LED drivers follow: PT4115 class
# modules are specified to about 20 kHz.
LED_PIO_HZ = 10_000_000
LED_PWM_HZ = 10_000

# Default capture timing, the values a profile or one of its captures does not
# set. Per capture, in time order: gap is how long every LED is off before the
# capture begins (the dark time of a dark capture, and where light lingering
# from the capture before decays), settle how long the LED is on before the
# sensor is told to integrate, delay how long the LED is off again before that
# (0 keeps it on into the integration; above 0 is a gated capture that
# integrates only what lingers after the pulse), and on how much longer the
# LED stays on after the integration starts. on has to cover the sensor's
# exposure, which at the TCS3448 settings above is 3 x 50 ms, with margin.
LED_GAP_MS = 20
LED_SETTLE_MS = 20
LED_DELAY_MS = 0
LED_ON_MS = 200

# Thermal limits per LED, checked against the profile at load time. on bounds
# a single pulse, settle included; duty bounds the mean over the sample
# interval, which is what a bare star board without heatsink tolerates for
# the 3 W LED. A LED with a duty limit of 1.0 is rated for continuous duty,
# which a steady profile needs, as its light stays on past any pulse limit.
LED_MAX_ON_MS = {"nir": 2000, "blue": 2000, "vis": 1000}
LED_MAX_MEAN_DUTY = {"nir": 1.0, "blue": 1.0, "vis": 0.2}

# =====================================================================
# Time (NTP)
# =====================================================================

# NTP server for ts: the Mac that also runs the broker, where chrony (in
# OrbStack) serves the LAN at stratum 2. An IP address, so asking it never
# blocks on DNS. "ntp_server" in secrets.json or "ntp" in a network entry
# overrides it.
NTP_SERVER_DEFAULT = _secrets.get("ntp_server") or "192.168.0.118"


def ntp_server_for(net: dict) -> str:
    """
    Returns the NTP server configured for a given network entry.

    :param net: Network dictionary as returned by the Wi-Fi connection helper
    :return: NTP server, host or IP
    :rtype: str
    """
    return net.get("ntp") or NTP_SERVER_DEFAULT


# A reply has to be read within this many ms of the request. The device's
# half of the round trip is the uncertainty of the sync, and ts needs the
# second: 250 ms bounds the error to 125 ms. On the LAN it takes about 35 ms.
NTP_MAX_RTT_MS = 250
# Without a reply by then the attempt has failed.
NTP_TIMEOUT_MS = 1000
# Between two syncs. The Pico's crystal drifts by tens of ppm, a few seconds
# a day at most; an hour keeps that around 0.1 s, and last_corr shows it.
NTP_RESYNC_S = 3600
# After a failed attempt, also before the first sync.
NTP_RETRY_S = 30

# =====================================================================
# SD-Card
# =====================================================================

# The card sits on SPI1. SCK, MOSI and MISO have to be pins of that SPI
# block (see the pinout); CS can be any GPIO.
SD_SPI_ID = _device("SD_SPI_ID", 1)
SD_PIN_SCK = _device("SD_PIN_SCK", 10)
SD_PIN_MOSI = _device("SD_PIN_MOSI", 11)
SD_PIN_MISO = _device("SD_PIN_MISO", 12)
SD_PIN_CS = _device("SD_PIN_CS", 13)
# Start low; raise once the wiring is verified (up to ~20-25 MHz). Per device,
# because what a given set of wires carries cleanly varies.
SD_SPI_BAUDRATE_HZ = _device("SD_SPI_BAUDRATE_HZ", 1_000_000)
SD_MOUNT_POINT = "/sd"

# Mount retries while the card is DEGRADED, see Storage.reconnect(). The
# delay doubles after every failed attempt, from MIN to MAX, and starts at
# MIN again once a mount succeeds. Every attempt builds new SPI and Pin
# objects and, without a card, waits out the driver's init timeouts, so it
# is not tried every cycle. 300 s keeps a card that is pushed back in from
# waiting longer than five minutes, well inside the flash buffer.
SD_REMOUNT_MIN_SECONDS = 10
SD_REMOUNT_MAX_SECONDS = 300

# =====================================================================
# Counters
# =====================================================================

# Boot and run counters on the Pico's internal LittleFS, one decimal number
# per file. Not .py or .mpy: tools/flash.py deletes those as stale code and
# keeps everything else, and a file named boot.py would even be executed.
BOOT_COUNTER_PATH = "/boot.cnt"
RUN_COUNTER_PATH = "/run.cnt"

# =====================================================================
# Data Logging
# =====================================================================

# Flush policy for the record log. file.flush() maps to the FatFs f_sync(),
# which pushes the dirty data sector and updates the directory entry, so one
# flush costs one to three block writes. Whichever bound is reached first
# triggers the flush: the record count bounds write amplification, the time
# bound keeps a stalled sampler from leaving records unflushed indefinitely.

# While the uplink is up an unflushed record is only lost if power fails AND
# the uplink was down, so this window can be wide.
LOG_FLUSH_RECORDS_ONLINE = 10
LOG_FLUSH_SECONDS_ONLINE = 60

# With the uplink down the card holds the only copy, so the window tightens.
# Four records is roughly one 512 byte sector at the sizes we write; flushing
# more often only rewrites the same partially filled sector, and every flush is
# another window in which a power cut can land mid-update to the FAT.
LOG_FLUSH_RECORDS_OFFLINE = 4
LOG_FLUSH_SECONDS_OFFLINE = 30

# RAM ring buffer held while the card is unavailable. Every record and error
# line goes into it, in arrival order, and it is replayed into the log once the
# card returns so the backup has no hole where the card was absent. When it is
# full the oldest line is dropped. Sized in minutes because that is the
# guarantee we reason about; deriving the record count keeps that guarantee
# honest if SAMPLE_INTERVAL changes. This count is what tele.buf.cap reports.
LOG_BUFFER_MINUTES = 15
LOG_BUFFER_RECORDS = LOG_BUFFER_MINUTES * 60 // SAMPLE_INTERVAL

# The bound that actually protects the heap. A data record with all its
# TCS3448 captures serialises to about 1.2 kB, so 180 of them would not fit
# next to the WLAN and MQTT buffers. Whichever bound is hit first drops lines,
# which makes the minute guarantee above hold only for small records.
# Starting value: tune it against gc.mem_free() during a card-out test.
LOG_BUFFER_BYTES = 48_000

# Flash buffer, the main buffer while the card is missing. Lines go to the
# Pico's internal LittleFS instead of RAM, so they survive a reboot as well
# as an outage; the RAM buffer above is only the fallback when a flash write
# fails. Two files of LOG_FLASH_BUFFER_BYTES / 2 each form a ring: lines are
# appended to one, and when it is full the other is deleted and becomes the
# current one. Only appends and whole-file deletes, which LittleFS spreads
# over the flash, and nothing is written while the card is there.
# Starting value: check what is free with os.statvfs('/') on the device
# (f_bsize * f_bfree) and raise it as far as the firmware files allow. The
# ring keeps between one and two halves, so at 1.2 kB every 5 s 128 kB holds
# between about 4.5 and 9 minutes. Wear: one 1.2 kB append every 5 s is
# about 20 MB a day while the card is out, a few times that once LittleFS
# rewrites the partly filled last block, spread over the free blocks. With
# about 1 MB free and 100 000 erase cycles that is still years of outages.
LOG_FLASH_BUFFER_BYTES = 128_000
LOG_FLASH_BUFFER_PATHS = ("/buf_a.jsonl", "/buf_b.jsonl")

# On device log location and the size at which a file is rotated.
# At about 1.2 kB per data record every 5 s, 1 MB is a new file roughly every
# 70 minutes, some 20 a day. Much smaller fills the directory: every mount
# lists it, FAT lookups slow down with thousands of entries, and the five
# digit file names run out at 100 000 files. Rotation does not change what a
# power cut can cost; that is the flush policy above.
LOG_DIR = SD_MOUNT_POINT + "/log"
LOG_ROTATE_BYTES = 1_000_000


def flush_policy(uplink_up: bool) -> tuple:
    """
    Returns the flush thresholds that apply for the current uplink state.

    With MQTT_ENABLED set to False the card is always the only copy of the
    data, so the offline policy applies regardless of the argument.

    :param uplink_up: Whether records are currently reaching the broker
    :return: Tuple of (record count, seconds) after which to flush
    :rtype: tuple
    """
    if MQTT_ENABLED and uplink_up:
        return LOG_FLUSH_RECORDS_ONLINE, LOG_FLUSH_SECONDS_ONLINE
    return LOG_FLUSH_RECORDS_OFFLINE, LOG_FLUSH_SECONDS_OFFLINE


# Every value is read, so the module is dropped. Clearing the name alone is not
# enough: sys.modules still holds it, and with it every global of devices.py.
_devices = None
sys.modules.pop("devices", None)
