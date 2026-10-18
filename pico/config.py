"""
Device Configuration file for Raspberry Pi Pico 2 W.

Do not include any secrets here. As this file will be version controlled.
"""

import json

import rp2  # type: ignore[import-untyped]
import ubinascii  # type: ignore[import-not-found]
from machine import ADC, I2C, SPI, Pin, unique_id

# Pins are referenced by there GPIO number, not the physical pin number

# =====================================================================
# Secrets: loaded from secrets.json at runtime
# =====================================================================

# For expected format see secrets_example.json

SECRETS_FILE = "secrets.json"


def load_secrets(file: str = SECRETS_FILE) -> dict:
    """
    Loading secrets from file.

    :param file:
    :return: None
    """
    try:
        with open(file) as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        print(f"Error loading secrets file: {e}")
        return {}


_secrets = load_secrets()

# =====================================================================
# Powermanagment
# =====================================================================

# Set Configuration for battery deployment
BATTERY_POWERED = False


# =====================================================================
# Wi-Fi
# =====================================================================


def _load_known_networks(secrets: dict) -> list:

    networks = secrets.get("wifi")
    if networks:
        return [n for n in networks]
    else:
        print("WARNING: No WiFi networks could be loaded from file.")
        return []


# The strongest visible network will be loaded first.
# Pie Pico 2W does not support multiple simultaneous Wi-Fi Connections.
WIFI_NETWORKS = _load_known_networks(_secrets)

# Seconds to wait before giving up connection attempts.
WIFI_CONNECT_TIMEOUT = 20
# Seconds between connection attempts.
WIFI_CONNECT_RETRY_DELAY = 10
# Seconds to settle after cycling the interface between two SSIDs.
WIFI_INTERFACE_RESET_DELAY = 1

# Country code for Wi-Fi to later configure it to follow local regulation.
WIFI_COUNTRY = "DE"  # Germany

# Sets the Wi-Fi Power managment
WIFI_POWER_MANAGEMENT = "PM_POWERSAVE" if BATTERY_POWERED else "PM_NONE"

# =====================================================================
# Networking
# =====================================================================


def _get_default_device_name() -> str:
    """
    Generates a unique device name based on the microcontroller's unique ID.

    Combines a fixed prefix with the last eight characters of the device's unique
    identifier to create a unique, human-readable device name.

    :return: A string representing the unique device name
    :rtype: str
    """
    chip_id = ubinascii.hexlify(unique_id()).decode("utf-8")
    return f"pie-pico-{chip_id[-8:]}"


# Device name for the network, automatically generated from device ID, can be
# overridden by setting this variable in secrets.json.
DEVICE_NAME = _secrets.get("device_name") or _get_default_device_name()

# Master switch for the MQTT uplink. When False the device never connects to a
# broker and never publishes, so the SD card is the only copy of the data and
# the offline flush policy below applies at all times.
MQTT_ENABLED = True

# Fallback if Wi-Fi entry ommits it.
MQTT_BROKER_DEFAULT = _secrets.get("mqtt_broker") or "192.168.0.118"

MQTT_PORT = 1883
MQTT_USER = _secrets.get("mqtt_user", "")
MQTT_PASSWORD = _secrets.get("mqtt_password", "")
MQTT_KEEPALIVE = 60

# Must be uniqe per device, should be achieved by unique device NAME
MQTT_TOPIC_PREFIX = f"platform/{DEVICE_NAME}"
MQTT_CLIENT_ID = DEVICE_NAME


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


# Topics derived from the prefix. One topic per record kind rather than one
# topic with a type field: it lets a subscriber take just the alerts, and it
# keeps the retained status message out of the data stream.
MQTT_TOPIC_DATA = MQTT_TOPIC_PREFIX + "/data"
MQTT_TOPIC_ERR = MQTT_TOPIC_PREFIX + "/err"
MQTT_TOPIC_ALERT = MQTT_TOPIC_PREFIX + "/alert"
MQTT_TOPIC_INFO = MQTT_TOPIC_PREFIX + "/info"

# Retained, and also the last will. A subscriber that connects long after the
# device did still learns whether it is alive, and a device that drops off the
# network without disconnecting gets its "offline" published by the broker.
MQTT_TOPIC_STATUS = MQTT_TOPIC_PREFIX + "/status"
MQTT_PAYLOAD_ONLINE = b"online"
MQTT_PAYLOAD_OFFLINE = b"offline"

# QoS 1 for anything that is data: at-least-once means the broker may see a
# record twice after a reconnect, which a log can live with, while QoS 0 means
# it may see it never, which it cannot.
MQTT_QOS_DATA = 1

# Seconds before a socket operation gives up. Without this a broker that goes
# silent without closing the connection hangs a QoS 1 publish forever, waiting
# for a PUBACK that is not coming.
MQTT_SOCKET_TIMEOUT = 5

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
# Alert-Levels
# =====================================================================
# Sets the levels for alerts

ALERT_HUMIDITY_HIGH = 0.30  # %, with 1.0 being 100 %
ALERT_TEMPERATURE_HIGH = 42.0  # °C
ALERT_TEMPERATURE_LOW = 2.0  # °C

# =====================================================================
# Sensors General
# =====================================================================

SAMPLE_INTERVAL = 5  # Seconds

# =====================================================================
# Sensors GPIO
# =====================================================================

# DHT22

DHT22_PIN_ID = 21

# DS18B20

# 1-Wire data line. Needs an external 4.7 kOhm pull-up to 3V3; the internal
# pull-up of the RP2350 is far too weak for the bus.
DS18B20_PIN_ID = 0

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
# four lines GND, VCC, SCL, SDA are wired. I2C0 puts SDA on GP4 and SCL on GP5;
# the pair is fixed by the hardware, an arbitrary pin cannot be used.
TCS3448_I2C_ID = 0
TCS3448_PIN_SDA = 4
TCS3448_PIN_SCL = 5
TCS3448_I2C_FREQ_HZ = 100_000
TCS3448_I2C_ADDRESS = 0x59

# Integration time is (ADC_TIME + 1) * (ADC_STEP + 1) * 2.78 us, so 30 * 600
# steps give roughly 50 ms per measurement and a full scale of 18000 counts.
TCS3448_ADC_TIME = 29
TCS3448_ADC_STEP = 599

# Analog gain as the driver's GAIN_X* index: 5 is x16. Raise it in dim light,
# lower it if the saturation flags in the status word come up.
TCS3448_ALS_GAIN = 5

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
LED_PIN_ID = {"nir": 16, "blue": 17, "vis": 18}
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

# Default capture timing, overridable per profile and per capture. settle is
# how long the LED is on before the sensor is told to integrate, on how much
# longer it stays on after that. on has to cover the sensor's exposure, which
# at the TCS3448 settings above is 3 x 50 ms, with margin.
LED_SETTLE_MS = 20
LED_ON_MS = 200

# Thermal limits per LED, checked against the profile at load time. on bounds
# a single pulse, settle included; duty bounds the mean over the sample
# interval, which is what a bare star board without heatsink tolerates for
# the 3 W LED.
LED_MAX_ON_MS = {"nir": 2000, "blue": 2000, "vis": 1000}
LED_MAX_MEAN_DUTY = {"nir": 1.0, "blue": 1.0, "vis": 0.2}

# =====================================================================
# Run profile
# =====================================================================

# Which captures a cycle takes, with what sensor settings and LED timing.
# Lives next to secrets.json on the device; unlike those it is not secret, so
# the repository's profile.json is the default that gets deployed. The
# format is documented in run_profile.py.
PROFILE_FILE = "profile.json"

# =====================================================================
# SD-Card
# =====================================================================

# SD-Card is accessed via SPI Interface
# Keep the position of the SPI interface pins in mind!
SD_SPI_ID = 1
SD_PIN_SCK = 10
SD_PIN_MOSI = 11
SD_PIN_MISO = 12
SD_PIN_CS = 13
SD_SPI_BAUDRATE_HZ = (
    1_000_000  # start low; can raise once wiring is verified (up to ~20-25 MHz)
)
SD_MOUNT_POINT = "/sd"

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
