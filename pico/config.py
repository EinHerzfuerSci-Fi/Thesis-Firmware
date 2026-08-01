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

def _load_known_networks(secrets:dict) -> list:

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

# Fallback if Wi-Fi entry ommits it.
MQTT_BROKER_DEFAULT = _secrets.get("mqtt_broker") or "192.168.0.118"

MQTT_PORT = 1883
MQTT_USER = _secrets.get("mqtt_user", "")
MQTT_PASSWORD = _secrets.get("mqtt_password", "")
MQTT_KEEPALIVE = 60

# Must be uniqe per device, should be achieved by unique device NAME
MQTT_TOPIC_PREFIX = f"platform/{DEVICE_NAME}"
MQTT_CLIENT_ID = DEVICE_NAME

def broker_for(net:dict) -> str:
    """
    Returns the broker address configured for a given network entry.

    :param net: Network dictionary as returned by the Wi-Fi connection helper
    :return: Broker address, or an empty string when discovery should run
    :rtype: str
    """
    if "broker" not in net:
        return MQTT_BROKER_DEFAULT
    return net["broker"] or ""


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
