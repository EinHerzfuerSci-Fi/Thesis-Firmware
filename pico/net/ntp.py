"""
Wall clock from an NTP server: the header field ts and the tele.ntp group.

A small SNTP client instead of the bundled ntptime, for two reasons. ntptime
drops the fraction of the server's timestamp and ignores the round trip, so
it can be off by more than a second, and ts has to be right to the second.
And it blocks in recv, which would stall the sampling loop.

Nothing here sets the RTC. A sync stores a pair: the device's up in ms
(clock.now_ms) and the Unix time in ms that belongs to it. ts is computed
from that pair and the up of the record, so ts and up always come from the
same instant, and a resync moves ts without touching up. The difference
between what the old pair predicted and what the new sync measures is
tele.ntp.last_corr, which is exactly the drift of the Pico's clock.

The exchange (RFC 4330): t1 when the request left, t4 when the reply was
read, both in up ms; T2 and T3 when the server received and sent, in Unix
ms. The server time T2..T3 matches the device's (t1 + t4) / 2 up to half
the round trip. A reply is only accepted if t4 - t1 stays within
NTP_MAX_RTT_MS, which bounds that error to well under the second ts needs.

service() never blocks: the request goes out non-blocking and the reply is
polled on later calls. t4 is when service() read it, not when it arrived,
so the main loop has to call service() often while it waits between
samples, or replies arrive too late and are discarded. Resolving a host
name blocks once; an IP address, as configured, does not.
"""

import socket
import struct

import clock
import config
from micropython import const

# err.module for everything this file reports.
MODULE: str = "ntp"

_EAGAIN: int = const(11)
_NTP_PORT: int = const(123)
_PACKET: int = const(48)

# Seconds from the NTP epoch (1900) to the Unix epoch (1970). Not const: it
# does not fit a small int, and ts never depends on MicroPython's epoch.
_NTP_TO_UNIX_S = 2208988800
# 2024-01-01 as an NTP timestamp. The seconds field wraps in February 2036;
# anything below this is taken as the next era, as ntptime does.
_MIN_NTP_S = 3913056000
_ERA_S = 1 << 32

# First byte of a request: leap indicator 0, version 4, mode 3 (client).
_REQUEST_FLAGS: int = const(0x23)
_MODE_SERVER: int = const(4)
_LEAP_ALARM: int = const(3)
_STRATUM_MAX: int = const(15)


def print_error(module: str, reason: str, code: int, state: str | None) -> None:
    """
    Default on_error: prints the error and stores nothing.

    :param module: err.module, always "ntp" from this file
    :param reason: err.reason
    :param code: err.code: an errno, or -1
    :param state: err.state, always None: the client has no Datenspec state
    :return: None
    """
    print("err {} {} {} {}".format(module, reason, code, state))


def _code(e) -> int:
    """err.code for an OSError: its errno, or -1 if it has none."""
    if e.args and isinstance(e.args[0], int):
        return e.args[0]
    return -1


def _unix_ms(packet, offset: int) -> int:
    """
    Reads one 64 bit NTP timestamp as Unix milliseconds.

    :param packet: The server's reply
    :param offset: Byte offset of the timestamp
    :return: Unix time in ms, fraction included
    :rtype: int
    """
    seconds, fraction = struct.unpack_from("!II", packet, offset)
    if seconds < _MIN_NTP_S:
        seconds += _ERA_S
    return (seconds - _NTP_TO_UNIX_S) * 1000 + ((fraction * 1000) >> 32)


class NtpClient:
    """SNTP client that keeps the up-to-Unix mapping for ts."""

    def __init__(
        self,
        server: str | None = None,
        now_ms=None,
        sock_mod=None,
        on_error=print_error,
    ) -> None:
        """
        Creates the client; the first request goes out on the first service().

        :param server: NTP server, host or IP; NTP_SERVER_DEFAULT if None
        :param now_ms: Milliseconds since boot; clock.now_ms if None
        :param sock_mod: The socket module; for the host tests
        :param on_error: Called as on_error(module, reason, code, state).
            Only the first of a run of identical errors is passed on; a
            successful sync starts a new run.
        """
        self._server: str = server or config.NTP_SERVER_DEFAULT
        self._now_ms = now_ms or clock.now_ms
        self._socket = sock_mod or socket
        self._on_error = on_error
        self._last_err: str | None = None

        self._addr = None
        self._sock: socket.socket | None = None
        self._t1: int = 0
        self._origin: bytes = b""
        self._requests: int = 0
        self._next_ms: int = 0

        # (up ms, Unix ms) of the last sync, None until the first.
        self._sync: tuple | None = None
        self._last_corr_ms: int = 0

    # =================================================================
    # Public API
    # =================================================================

    @property
    def synced(self) -> bool:
        """Whether a sync succeeded in this boot, i.e. ts is not null."""
        return self._sync is not None

    def unix_s(self, up_ms: int) -> int | None:
        """
        Returns ts for a record taken at up_ms, or None before a sync.

        Passed to RecordBuilder as unix_s. Floors like time.time() does.

        :param up_ms: The record's up in ms since boot
        :return: Unix seconds UTC, or None while unsynchronised
        :rtype: int | None
        """
        if self._sync is None:
            return None
        sync_up, sync_unix = self._sync
        return (sync_unix + up_ms - sync_up) // 1000

    def tele(self) -> dict | None:
        """
        The tele.ntp group: null until the first sync of this boot.

        last_corr of the first sync is 0.0: before it there was no estimate
        to correct.

        :return: {"last_up", "last_corr"} in seconds, or None
        :rtype: dict | None
        """
        if self._sync is None:
            return None
        return {
            "last_up": self._sync[0] / 1000,
            "last_corr": self._last_corr_ms / 1000,
        }

    def set_server(self, server: str) -> None:
        """
        Switches to another server, e.g. after joining another network.

        The current mapping stays: it is still the best estimate until the
        new server answers, which it is asked right away.

        :param server: NTP server, host or IP
        :return: None
        """
        self._close()
        self._server = server
        self._addr = None
        self._next_ms = 0

    def service(self) -> None:
        """
        Advances the exchange; call it every cycle and while idle. Never blocks.

        Sends a request when one is due, otherwise checks for the reply to
        the request in flight. Resyncs every NTP_RESYNC_S, retries a failed
        attempt after NTP_RETRY_S.

        :return: None
        """
        now: int = self._now_ms()
        if self._sock is None:
            if now >= self._next_ms:
                self._send()
        else:
            self._poll(now)

    def close(self) -> None:
        """Drops a request in flight, e.g. when Wi-Fi goes down."""
        self._close()
        self._next_ms = self._now_ms() + config.NTP_RETRY_S * 1000

    # =================================================================
    # Internals
    # =================================================================

    def _send(self) -> None:
        """Sends one request without blocking; a failure schedules a retry."""
        try:
            if self._addr is None:
                self._addr = self._socket.getaddrinfo(self._server, _NTP_PORT)[0][-1]
        except OSError as e:
            self._failed("resolve failed", _code(e))
            return

        # The transmit timestamp is a nonce: the server echoes it as the
        # originate timestamp, which ties a reply to this request and drops
        # a late one from an earlier request.
        self._requests += 1
        packet = bytearray(_PACKET)
        packet[0] = _REQUEST_FLAGS
        struct.pack_into("!II", packet, 40, self._requests, self._now_ms())
        self._origin = bytes(packet[40:48])

        try:
            sock = self._socket.socket(self._socket.AF_INET, self._socket.SOCK_DGRAM)
            self._sock = sock
            sock.setblocking(False)
            self._t1 = self._now_ms()
            sock.sendto(packet, self._addr)
        except OSError as e:
            self._failed("send failed", _code(e))

    def _poll(self, now: int) -> None:
        """
        Reads the reply if there is one, or gives up after NTP_TIMEOUT_MS.

        :param now: up in ms at this call
        :return: None
        """
        sock = self._sock
        if sock is None:
            return
        try:
            reply = sock.recv(_PACKET)
        except OSError as e:
            if _code(e) != _EAGAIN:
                self._failed("receive failed", _code(e))
            elif now - self._t1 > config.NTP_TIMEOUT_MS:
                self._failed("no reply", _EAGAIN)
            return

        t4: int = self._now_ms()
        rtt: int = t4 - self._t1
        if rtt > config.NTP_MAX_RTT_MS:
            # Arrived or read too late; its midpoint would be too uncertain.
            self._failed("reply too late", -1)
            return
        reason = self._check(reply)
        if reason is not None:
            self._failed(reason, -1)
            return

        mid_up = (self._t1 + t4) // 2
        mid_unix = (_unix_ms(reply, 32) + _unix_ms(reply, 40)) // 2
        if self._sync is None:
            self._last_corr_ms = 0
        else:
            predicted = self._sync[1] + mid_up - self._sync[0]
            self._last_corr_ms = mid_unix - predicted
        self._sync = (mid_up, mid_unix)

        self._close()
        self._last_err = None
        self._next_ms = t4 + config.NTP_RESYNC_S * 1000

    def _check(self, reply) -> str | None:
        """
        Returns why a reply cannot be used, or None if it can.

        :param reply: Bytes received from the server
        :return: err.reason, or None for a usable reply
        :rtype: str | None
        """
        if len(reply) < _PACKET:
            return "reply too short"
        flags = reply[0]
        if flags & 0x07 != _MODE_SERVER:
            return "reply not from a server"
        if flags >> 6 == _LEAP_ALARM:
            return "server not synchronised"
        if not 1 <= reply[1] <= _STRATUM_MAX:
            # Stratum 0 is a kiss-o'-death: the server asks us to back off.
            return "server refused"
        if bytes(reply[24:32]) != self._origin:
            return "reply to another request"
        return None

    def _failed(self, reason: str, error_code: int) -> None:
        """
        Ends the attempt, reports it and schedules the retry.

        :param reason: err.reason
        :param error_code: err.code
        :return: None
        """
        self._close()
        self._next_ms = self._now_ms() + config.NTP_RETRY_S * 1000
        self._report_error(reason, error_code)

    def _close(self) -> None:
        """Closes the socket of a request in flight, if there is one."""
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _report_error(self, reason: str, error_code: int) -> None:
        """
        Hands one error to on_error, with the same rules as the uplink.

        :param reason: err.reason
        :param error_code: err.code
        :return: None
        """
        error_key = "{}:{}".format(reason, error_code)
        if self._last_err == error_key:
            return
        self._last_err = error_key
        try:
            self._on_error(MODULE, reason, error_code, None)
        except Exception as e:  # noqa: BLE001
            print("ntp: on_error failed:", repr(e))
