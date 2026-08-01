"""
Wi-Fi helper supporting multiple known networks.
"""

import json
import sys
import time

import config
import network
import rp2


# =====================================================================
# Errors
# =====================================================================
class WiFiError(RuntimeError):
    """Raised when no configured network could be joined."""


# =====================================================================
# Helper Functions
# =====================================================================


def _candidates(wlan, networks: list) -> list:
    """
    Orders known networks: visible ones by signal strength, then the rest.

    :param wlan: Active WLAN interface in station mode
    :param networks: Known networks from the configuration
    :return: Networks in the order they should be attempted
    :rtype: list
    """
    seen = {}
    try:
        for ssid, _bssid, _ch, rssi, _sec, _hidden in wlan.scan():
            name = ssid.decode()
            if name and rssi > seen.get(name, -128):
                seen[name] = rssi
    except OSError:
        pass  # scan can fail right after activation; fall back to declared order

    visible = [n for n in networks if n["ssid"] in seen]
    visible.sort(key=lambda n: seen[n["ssid"]], reverse=True)
    rest = [n for n in networks if n["ssid"] not in seen]
    return visible + rest


def _reset(wlan) -> None:
    """
    Cycles the interface so a failed attempt does not poison the next one.

    :param wlan: WLAN interface to cycle
    :return: None
    """
    try:
        wlan.disconnect()
    except OSError:
        pass
    wlan.active(False)
    time.sleep(config.WIFI_INTERFACE_RESET_DELAY)
    wlan.active(True)
    time.sleep(config.WIFI_INTERFACE_RESET_DELAY)


def connect(networks: list = None) -> tuple:
    """
    Connects to the first reachable network from the configuration.

    :param networks: Optional override for config.WIFI_NETWORKS
    :return: Tuple of the connected WLAN interface and the network entry used
    :rtype: tuple
    :raises WiFiError: If no configured network accepted the connection
    """
    networks = networks if networks is not None else config.WIFI_NETWORKS
    if not networks:
        raise WiFiError("no networks configured in secrets.json")

    # Configures the Wi-Fi Module to align with local regulations.
    rp2.country(config.WIFI_COUNTRY)

    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    wlan.config(pm=getattr(network.WLAN, config.WIFI_POWER_MANAGEMENT))

    timeout_ms = int(config.WIFI_CONNECT_TIMEOUT * 1000)
    errors = []

    for net in _candidates(wlan, networks):
        if net.get("ifconfig"):
            wlan.ifconfig(tuple(net["ifconfig"]))

        wlan.connect(net["ssid"], net.get("password"))
        deadline = time.ticks_add(time.ticks_ms(), timeout_ms)
        status = network.STAT_CONNECTING

        while time.ticks_diff(deadline, time.ticks_ms()) > 0:
            status = wlan.status()
            if status == network.STAT_GOT_IP:
                return wlan, net
            if status < 0:  # -1 fail, -2 no AP found, -3 wrong password
                break
            time.sleep_ms(200)

        errors.append(f"{net['ssid']}: status {status}")
        _reset(wlan)

    raise WiFiError("no network joined ({})".format(", ".join(errors)))


def resolve_broker(wlan, net: dict) -> str:
    """
    Determines the broker address for the network that was joined.

    Uses the entry's ``broker`` field when set. If it is null and discovery is
    enabled, probes the local subnet for a host accepting connections on the
    MQTT port - intended for the iPhone hotspot, where the macOS address
    depends on DHCP join order.

    :param wlan: Connected WLAN interface
    :param net: Network entry returned by :func:`connect`
    :return: Broker address
    :rtype: str
    :raises WiFiError: If discovery is required but finds no broker
    """
    broker = config.broker_for(net)
    if broker:
        return broker
    if not config.MQTT_BROKER_DISCOVERY:
        return config.MQTT_BROKER_DEFAULT

    own_ip = wlan.ifconfig()[0]
    prefix = own_ip.rsplit(".", 1)[0] + "."

    for host in range(2, config.MQTT_BROKER_PROBE_HOSTS + 2):
        addr = prefix + str(host)
        if addr == own_ip:
            continue
        sock = socket.socket()  # noqa: F821
        sock.settimeout(config.MQTT_BROKER_PROBE_TIMEOUT)
        try:
            sock.connect(socket.getaddrinfo(addr, config.MQTT_PORT)[0][-1])  # noqa: F821
            return addr
        except OSError:
            continue
        finally:
            sock.close()

    raise WiFiError(f"no broker found on {prefix}0/28")
