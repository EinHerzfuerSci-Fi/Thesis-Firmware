"""
The device's description and health: bodies of the info and tele records.

info goes out once per boot, after the card is mounted and the uplink has
had its first try, and is retained on the broker: whoever subscribes later
still learns what the device is, how it is wired and which profiles it can
run. The uplink keeps the line and re-sends it on every reconnect.

tele goes out about every TELE_INTERVAL_S, inside and outside runs, and is
the health snapshot of the device: heap, chip temperature, Wi-Fi, MQTT,
card, RAM buffer and NTP. Every group but sys and wlan comes ready-made
from its module (Storage.tele_sd, MQTT_Handler.tele_mqtt, NtpClient.tele),
so this module only collects them.

sys.vsys is always null. On the Pico 2 W, GP29 (ADC3), which reads VSYS
through a divider on the plain Pico, is shared with the clock line of the
wireless chip's SPI bus; reading it means taking the pin from the WLAN
driver and setting GP25 high meanwhile, which can drop the link. The data
spec allows null for a board that cannot measure it.

Reading the hardware is kept behind small functions that the tests replace,
so the bodies are checked against the data spec on the host.
"""

import gc

import clock
from config import (
    DEVICE_NAME,
    DS18B20_RESOLUTION_BITS,
    TCS3448_SMUX_CYCLES,
    TCS3448_SMUX_MODE,
    TELE_INTERVAL_S,
)
from datenspec_const import (
    F_AGC,
    F_BUF,
    F_CPU_TEMP,
    F_DEVICE_NAME,
    F_DHT22,
    F_DS18B20,
    F_LEDS,
    F_MEM_FREE,
    F_MQTT,
    F_NTP,
    F_PIO,
    F_PROFILES,
    F_PWM,
    F_RESET_CAUSE,
    F_RESOLUTION_BITS,
    F_ROM,
    F_RSSI,
    F_SD,
    F_SENSORS,
    F_SMUX_MODE,
    F_SSID,
    F_SYS,
    F_TCS3448,
    F_VSYS,
    F_WLAN,
)

# machine.reset_cause() values by name, as the rp2 port defines them.
# SOFT_RESET never comes back there: a soft reset leaves the chip running,
# so reset_cause still reports the hardware reset before it.
_RESET_NAMES = (
    "PWRON_RESET",
    "HARD_RESET",
    "WDT_RESET",
    "DEEPSLEEP_RESET",
    "SOFT_RESET",
)

# ADC input of the chip's temperature sensor on the RP2350A of the Pico 2 W.
_ADC_CORE_TEMP = 4

# RP2350 datasheet, ADC temperature sensor: 0.706 V at 27 °C, falling by
# 1.721 mV per °C. read_u16 scales the 12 bit result to 16 bit of 3.3 V.
_TEMP_V_27 = 0.706
_TEMP_V_PER_C = 0.001721
_ADC_V_PER_COUNT = 3.3 / 65535

# Channels the TCS3448 reads per SMUX cycle.
_SMUX_CHANNELS_PER_CYCLE = 6


# =====================================================================
# Hardware readings
# =====================================================================


def reset_cause(machine_mod=None) -> str:
    """
    The cause of the last reset as its name in machine, for info.sys.

    :param machine_mod: The machine module; imported if None
    :return: e.g. "PWRON_RESET", or "UNKNOWN_<n>" for a value without name
    :rtype: str
    """
    if machine_mod is None:
        import machine as machine_mod
    cause = machine_mod.reset_cause()
    for name in _RESET_NAMES:
        if getattr(machine_mod, name, None) == cause:
            return name
    return "UNKNOWN_" + str(cause)


def mem_free() -> int:
    """
    Free heap after a collection, for tele.sys.mem_free.

    Collecting first makes the value comparable between records: without it
    the number mostly says how long ago the collector last ran.

    :return: Bytes free on the heap
    :rtype: int
    """
    gc.collect()
    return gc.mem_free()  # type: ignore[attr-defined]


def cpu_temp(adc=None) -> float:
    """
    Temperature of the RP2350 die, for tele.sys.cpu_temp.

    The sensor sits on the die, so it reads a few degrees above the air and
    rises while the WLAN transmits; 

    :param adc: An ADC on the temperature input; created if None
    :return: °C, rounded to 0.1
    :rtype: float
    """
    if adc is None:
        from machine import ADC

        adc = ADC(_ADC_CORE_TEMP)
    volts = adc.read_u16() * _ADC_V_PER_COUNT
    return round(27 - (volts - _TEMP_V_27) / _TEMP_V_PER_C, 1)


def wlan_group(wlan) -> dict | None:
    """
    The tele.wlan group: signal and SSID of the access point.

    :param wlan: The station interface, or None if it never came up
    :return: {"rssi", "ssid"}, or None while not associated
    :rtype: dict | None
    """
    if wlan is None:
        return None
    try:
        if not wlan.isconnected():
            return None
        return {F_RSSI: wlan.status("rssi"), F_SSID: wlan.config("ssid")}
    except (OSError, ValueError):
        # The driver refuses status() while the link is going down.
        return None


# =====================================================================
# info
# =====================================================================


def ds18b20_rom(sensors: list) -> str | None:
    """
    info.ds18b20.rom from the sensors a bus scan found.

    The data spec allows one DS18B20 per device. With none, or with more
    than one, no ROM is the device's, and data carries m.ds18b20 null.

    :param sensors: Hex IDs, DS18B20.sensors
    :return: The ROM ID, or None
    :rtype: str | None
    """
    return sensors[0] if len(sensors) == 1 else None


def smux_channels(mode: int = TCS3448_SMUX_MODE) -> int:
    """
    info.tcs3448.smux_mode: the SMUX mode as channels per measurement.

    The register value (0, 2, 3) means nothing outside the datasheet; the
    data spec names the mode by its channel count, 6, 12 or 18.

    :param mode: The SMUX mode register value
    :return: Channels per measurement
    :rtype: int
    """
    return _SMUX_CHANNELS_PER_CYCLE * TCS3448_SMUX_CYCLES[mode]


def info_body(
    sensors: dict,
    rom: str | None,
    leds: dict,
    profiles: dict,
    sd: dict | None,
    cause: str,
    agc: bool = False,
) -> dict:
    """
    The body of the info record.

    :param sensors: The sensors group: {"ds18b20", "dht22", "tcs3448"} as
        found at boot
    :param rom: info.ds18b20.rom, see ds18b20_rom
    :param leds: leds, pio and pwm, as drivers.leds.describe returns them
    :param profiles: The profiles group, run_profile.profiles_info()
    :param sd: The sd group, Storage.info_sd(), None without a card
    :param cause: info.sys.reset_cause, see reset_cause
    :param agc: Whether the active run regulates the gain; False outside a
        run, which at boot is always the case
    :return: Every field of info after the header
    :rtype: dict
    """
    return {
        F_SYS: {F_DEVICE_NAME: DEVICE_NAME, F_RESET_CAUSE: cause},
        F_SENSORS: sensors,
        F_DS18B20: {F_RESOLUTION_BITS: DS18B20_RESOLUTION_BITS, F_ROM: rom},
        F_TCS3448: {F_SMUX_MODE: smux_channels(), F_AGC: agc},
        F_LEDS: leds[F_LEDS],
        F_PROFILES: profiles,
        F_PIO: leds[F_PIO],
        F_PWM: leds[F_PWM],
        F_SD: sd,
    }


def sensors_group(ds18b20: bool, dht22: bool, tcs3448: bool) -> dict:
    """
    info.sensors: which sensors answered at boot.

    :param ds18b20: A DS18B20 was found on the bus
    :param dht22: The DHT22 answered a read
    :param tcs3448: The TCS3448 answered its ID check
    :return: The sensors group
    :rtype: dict
    """
    return {F_DS18B20: ds18b20, F_DHT22: dht22, F_TCS3448: tcs3448}


# =====================================================================
# tele
# =====================================================================


class Telemetry:
    """Says when tele is due and collects its body from the modules."""

    def __init__(
        self,
        store,
        uplink,
        ntp,
        wlan=None,
        now_ms=None,
        interval_s: int = TELE_INTERVAL_S,
        read_mem=None,
        read_temp=None,
    ) -> None:
        """
        Binds the modules; the first tele is due one interval from now.

        :param store: The Storage, for sd and buf
        :param uplink: The MQTT_Handler, for mqtt
        :param ntp: The NtpClient, for ntp
        :param wlan: The station interface, or None without Wi-Fi
        :param now_ms: Milliseconds since boot; clock.now_ms if None
        :param interval_s: Seconds between two tele records
        :param read_mem: Returns the free heap; mem_free if None
        :param read_temp: Returns the chip temperature; cpu_temp if None
        """
        self._store = store
        self._uplink = uplink
        self._ntp = ntp
        self._wlan = wlan
        self._now_ms = now_ms or clock.now_ms
        self._interval_ms: int = interval_s * 1000
        self._read_mem = read_mem or mem_free
        self._read_temp = read_temp or cpu_temp
        self._next_ms: int = self._now_ms() + self._interval_ms

    def due(self) -> bool:
        """
        Whether a tele record is due now; if so, schedules the next one.

        The schedule keeps its own grid, so a cycle that ran late does not
        push every later tele back. After an outage longer than an interval
        (a blocking reconnect) it restarts from now instead of catching up
        with a burst of tele records.

        :return: True once per interval
        :rtype: bool
        """
        now: int = self._now_ms()
        if now < self._next_ms:
            return False
        self._next_ms += self._interval_ms
        if self._next_ms <= now:
            self._next_ms = now + self._interval_ms
        return True

    def body(self) -> dict:
        """
        The body of a tele record, read now.

        :return: Every field of tele after the header
        :rtype: dict
        """
        return {
            F_SYS: {
                F_MEM_FREE: self._read_mem(),
                F_CPU_TEMP: self._read_temp(),
                F_VSYS: None,
            },
            F_WLAN: wlan_group(self._wlan),
            F_MQTT: self._uplink.tele_mqtt(),
            F_SD: self._store.tele_sd(),
            F_BUF: self._store.tele_buf(),
            F_NTP: self._ntp.tele(),
        }
