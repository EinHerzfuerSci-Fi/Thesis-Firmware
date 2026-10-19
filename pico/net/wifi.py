"""
Wi-Fi: joining one of the known networks, and staying joined.

connect() is the blocking join at boot. Link takes over in the loop: it
notices a lost link and joins again, one short step per call, so a Wi-Fi
outage never holds up a sample or starves the watchdog.
"""

import json
import socket
import sys
import time

import config
import log
import network
import rp2
from datenspec_const import LVL_INFO, LVL_WARN

# MicroPython-only; CPython's typeshed, which mypy reads for time, lacks them.
_ticks_ms = time.ticks_ms  # type: ignore[attr-defined]
_ticks_add = time.ticks_add  # type: ignore[attr-defined]
_ticks_diff = time.ticks_diff  # type: ignore[attr-defined]

# err.module and log module for everything this file reports.
MODULE: str = "wifi"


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
            try:
                name = ssid.decode()
            except UnicodeError:
                # A neighbour's SSID is not UTF-8. None of ours is like
                # that, and it must not end the boot: UnicodeError is a
                # ValueError, which the OSError below does not cover.
                continue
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


def interface():
    """
    The station interface, active and set up for this country.

    network.WLAN(STA_IF) is the same object every time, so calling this
    again is harmless.

    :return: The station interface
    """
    # Configures the Wi-Fi Module to align with local regulations.
    rp2.country(config.WIFI_COUNTRY)

    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    wlan.config(pm=getattr(network.WLAN, config.WIFI_POWER_MANAGEMENT))
    return wlan


def connect(networks: list = None, wlan=None) -> tuple:
    """
    Connects to the first reachable network from the configuration.

    Blocks up to WIFI_CONNECT_TIMEOUT per network; for the boot only, the
    loop keeps the link with Link.

    :param networks: Optional override for config.WIFI_NETWORKS
    :param wlan: The interface to join with, or None for interface()
    :return: Tuple of the connected WLAN interface and the network entry used
    :rtype: tuple
    :raises WiFiError: If no configured network accepted the connection
    """
    networks = networks if networks is not None else config.WIFI_NETWORKS
    if not networks:
        raise WiFiError("no networks configured in secrets.json")

    if wlan is None:
        wlan = interface()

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


# =====================================================================
# Keeping the link
# =====================================================================

# Link states. Internal only: tele.wlan reports the association, not these.
UP = 0
"""Joined; isconnected() holds."""
LOST = 1
"""The link dropped; the driver gets WIFI_LINK_GRACE_S to rejoin on its own."""
WAITING = 2
"""Not joined; the next round of attempts waits for the backoff."""
JOINING = 3
"""One network's join is under way; its status is polled every step."""


class Link:
    """
    Keeps the station joined, in steps short enough for the main loop.

    service() is called once per cycle and never blocks: wlan.connect()
    only starts a join, whose status the following calls read. A lost link
    gets WIFI_LINK_GRACE_S for the driver to come back by itself, then a
    round of attempts goes through the known networks, the one last joined
    first, each with WIFI_CONNECT_TIMEOUT. A round that joins none waits
    WIFI_CONNECT_RETRY_DELAY, doubling up to WIFI_RECONNECT_MAX_SECONDS,
    before the next.

    There is no scan here, unlike connect(): a scan blocks for seconds.

    A successful join calls on_join(wlan, net), where the caller resolves
    the broker and the NTP server for that network. A round that fails is
    reported through on_error once per outage, not once per round.
    """

    def __init__(
        self,
        wlan,
        net: dict | None = None,
        networks: list | None = None,
        on_join=None,
        on_error=None,
    ):
        """
        Takes over the interface after the boot's connect().

        :param wlan: The station interface, joined or not
        :param net: The network connect() joined, or None if it failed
        :param networks: Known networks, None for config.WIFI_NETWORKS
        :param on_join: Called as on_join(wlan, net) after every join the
            loop makes, not for the one at boot; None for nothing
        :param on_error: Called as on_error(module, reason, code, state)
            for a round that joined no network; None for nothing
        """
        self._wlan = wlan
        self._net: dict | None = net
        self._networks: list = (
            networks if networks is not None else config.WIFI_NETWORKS
        )
        self._on_join = on_join
        self._on_error = on_error

        self._round: list = []
        self._joining: dict | None = None
        self._deadline_ms: int = 0
        self._failures: list = []
        self._reported: bool = False

        self._delay_s: int = config.WIFI_CONNECT_RETRY_DELAY
        self._since_ms: int = _ticks_ms()
        if net is not None and wlan.isconnected():
            self._state = UP
        else:
            # connect() just spent its timeouts on every network.
            self._state = WAITING
            self._schedule_round()

    @property
    def wlan(self):
        """The station interface, for tele.wlan."""
        return self._wlan

    @property
    def state(self) -> int:
        """The internal state, one of UP, LOST, WAITING, JOINING."""
        return self._state

    def up(self) -> bool:
        """Whether the station holds an address; link_up for the uplink."""
        return self._wlan.isconnected()

    def _schedule_round(self) -> None:
        """Arms the backoff and doubles the delay for the round after."""
        self._since_ms = _ticks_add(_ticks_ms(), self._delay_s * 1000)
        self._delay_s = min(self._delay_s * 2, config.WIFI_RECONNECT_MAX_SECONDS)

    def _due(self) -> bool:
        return _ticks_diff(self._since_ms, _ticks_ms()) <= 0

    def _start_round(self) -> None:
        """Queues every known network, the one last joined first."""
        last = self._net
        self._round = [n for n in self._networks if n is not last]
        if last is not None and last in self._networks:
            self._round.insert(0, last)
        self._failures = []
        self._join_next()

    def _join_next(self) -> None:
        """Starts the next join of the round, or ends a round that is done."""
        if not self._round:
            self._round_failed()
            return
        net = self._round.pop(0)
        try:
            self._wlan.disconnect()
        except OSError:
            pass
        try:
            if net.get("ifconfig"):
                self._wlan.ifconfig(tuple(net["ifconfig"]))
            self._wlan.connect(net["ssid"], net.get("password"))
        except OSError as e:
            self._failures.append((net["ssid"], e.args[0] if e.args else 0))
            self._join_next()
            return
        self._joining = net
        self._deadline_ms = _ticks_add(
            _ticks_ms(), int(config.WIFI_CONNECT_TIMEOUT * 1000)
        )
        self._state = JOINING

    def _round_failed(self) -> None:
        """Waits for the next round; reports the first failed one."""
        self._joining = None
        self._state = WAITING
        self._schedule_round()
        if self._reported or self._on_error is None:
            return
        self._reported = True
        detail = ", ".join("{}: status {}".format(*f) for f in self._failures)
        code = self._failures[-1][1] if self._failures else 0
        try:
            self._on_error(MODULE, "no network joined ({})".format(detail), code, None)
        except Exception as e:  # noqa: BLE001
            print("wifi: on_error failed:", repr(e))

    def _joined(self, net: dict) -> None:
        """Back on a network: resets the backoff and hands over to on_join."""
        self._net = net
        self._joining = None
        self._state = UP
        self._delay_s = config.WIFI_CONNECT_RETRY_DELAY
        self._reported = False
        log.log(LVL_INFO, MODULE, "joined", {"ssid": net["ssid"]})
        if self._on_join is not None:
            self._on_join(self._wlan, net)

    def _poll_join(self) -> None:
        """Reads the status of the join under way."""
        net = self._joining
        assert net is not None  # JOINING always has one
        status = self._wlan.status()
        if status == network.STAT_GOT_IP:
            self._joined(net)
            return
        # -1 fail, -2 no AP found, -3 wrong password
        if status < 0 or _ticks_diff(self._deadline_ms, _ticks_ms()) <= 0:
            self._failures.append((net["ssid"], status))
            self._join_next()

    def service(self) -> None:
        """
        One step of keeping the link; call it once per cycle.

        :return: None
        """
        if not self._networks:
            return
        if self._state == UP:
            if not self._wlan.isconnected():
                self._state = LOST
                self._since_ms = _ticks_add(
                    _ticks_ms(), config.WIFI_LINK_GRACE_S * 1000
                )
                log.log(LVL_WARN, MODULE, "link lost")
        elif self._state == LOST:
            if self._wlan.isconnected():
                self._state = UP
                log.log(LVL_INFO, MODULE, "link back")
            elif self._due():
                self._start_round()
        elif self._state == WAITING:
            if self._due():
                self._start_round()
        elif self._state == JOINING:
            self._poll_join()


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
        sock = socket.socket()
        sock.settimeout(config.MQTT_BROKER_PROBE_TIMEOUT)
        try:
            sock.connect(socket.getaddrinfo(addr, config.MQTT_PORT)[0][-1])
            return addr
        except OSError:
            continue
        finally:
            sock.close()

    raise WiFiError(f"no broker found on {prefix}0/28")
