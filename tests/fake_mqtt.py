"""
Stand-ins for the network below the MQTT layer.

FakeSocket feeds raw MQTT packets into the real umqtt.simple, so its protocol
code and the _Client corrections run unchanged. FakeClient replaces the whole
client for the handler tests, with switches for every failure the handler has
to survive.
"""

import errno
import struct


class WouldHang(Exception):
    """A blocking read with no data and no timeout: on a Pico, forever."""


class FakeSocket:
    """
    A socket with MicroPython's semantics, as far as umqtt.simple uses them.

    read(n) returns up to n bytes. With nothing to read it returns None when
    non-blocking, raises ETIMEDOUT with a timeout, and raises WouldHang when
    fully blocking, which is the case the _Client fix is about.
    """

    def __init__(self, rx: bytes = b""):
        self.rx = bytearray(rx)
        self.tx = bytearray()
        self.timeout: float | None = None
        self.closed = False

    def feed(self, data: bytes) -> None:
        self.rx += data

    def settimeout(self, value) -> None:
        self.timeout = value

    def setblocking(self, flag: bool) -> None:
        self.timeout = None if flag else 0

    def read(self, n: int):
        if not self.rx:
            if self.timeout == 0:
                return None
            if self.timeout is None:
                raise WouldHang
            raise OSError(errno.ETIMEDOUT, "timed out")
        out = bytes(self.rx[:n])
        del self.rx[:n]
        return out

    def write(self, data, n=None) -> int:
        chunk = bytes(data if n is None else data[:n])
        self.tx += chunk
        return len(chunk)

    def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------
# MQTT 3.1.1 packets, broker to client
# ---------------------------------------------------------------------


def _remaining_length(n: int) -> bytes:
    out = bytearray()
    while True:
        byte, n = n & 0x7F, n >> 7
        out.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(out)


def publish_packet(topic: bytes, payload: bytes, qos: int = 1, pid: int = 7) -> bytes:
    body = struct.pack("!H", len(topic)) + topic
    if qos:
        body += struct.pack("!H", pid)
    body += payload
    return bytes([0x30 | qos << 1]) + _remaining_length(len(body)) + body


def puback(pid: int) -> bytes:
    return b"\x40\x02" + struct.pack("!H", pid)


def suback(pid: int, granted: int = 1) -> bytes:
    return b"\x90\x03" + struct.pack("!H", pid) + bytes([granted])


CONNACK_OK = b"\x20\x02\x00\x00"
PINGRESP = b"\xd0\x00"


# ---------------------------------------------------------------------
# Whole-client fake for the handler
# ---------------------------------------------------------------------


class FakeClient:
    """
    Replaces _Client for MQTT_Handler. Records what the handler does with it.

    Failure switches, each an exception instance to raise:
    fail_connect, fail_subscribe, fail_publish, fail_ping, fail_check.
    inbox holds (topic, payload) pairs that check_msg() delivers one per call;
    deliver_during_publish delivers to the callback from inside publish(), as
    umqtt does while it waits for the PUBACK.
    """

    instances: list = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.sock = FakeSocket()
        self.cb = None
        self.will = None
        self.connected_with = None
        self.subscribed: list = []
        self.published: list = []
        self.pings = 0
        self.disconnected = False
        self.last_rx_ms = 0
        self.inbox: list = []
        self.deliver_during_publish: list = []
        self.fail_connect = None
        self.fail_subscribe = None
        self.fail_publish = None
        self.fail_ping = None
        self.fail_check = None
        self.calls: list = []
        FakeClient.instances.append(self)

    def set_callback(self, f) -> None:
        self.calls.append("set_callback")
        self.cb = f

    def set_last_will(self, topic, msg, retain=False, qos=0) -> None:
        self.calls.append("set_last_will")
        self.will = (topic, msg, retain, qos)

    def connect(self, clean_session=True, timeout=None):
        self.calls.append("connect")
        self.connected_with = {"clean_session": clean_session, "timeout": timeout}
        if self.fail_connect is not None:
            raise self.fail_connect
        return 0

    def subscribe(self, topic, qos=0) -> None:
        self.calls.append("subscribe")
        if self.fail_subscribe is not None:
            raise self.fail_subscribe
        self.subscribed.append((topic, qos))

    def publish(self, topic, msg, retain=False, qos=0) -> None:
        self.calls.append("publish")
        while self.deliver_during_publish:
            self.cb(*self.deliver_during_publish.pop(0))
        if self.fail_publish is not None:
            raise self.fail_publish
        self.published.append((topic, msg, retain, qos))

    def ping(self) -> None:
        self.calls.append("ping")
        if self.fail_ping is not None:
            raise self.fail_ping
        self.pings += 1

    def check_msg(self):
        if self.fail_check is not None:
            raise self.fail_check
        if not self.inbox:
            return None
        item = self.inbox.pop(0)
        if item == "pingresp":
            return 0xD0
        self.cb(*item)
        return 0x32

    def disconnect(self) -> None:
        self.calls.append("disconnect")
        self.disconnected = True
