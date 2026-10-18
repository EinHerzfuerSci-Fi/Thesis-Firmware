"""
The _Client corrections, run against the real vendored umqtt.simple.

Several tests run the same scenario against upstream's MQTTClient too, to show
the defect the correction is for.
"""

import errno

import pytest
from fake_mqtt import (
    PINGRESP,
    FakeSocket,
    WouldHang,
    puback,
    publish_packet,
)
from mqtt_helper import _Client
from umqtt.simple import MQTTClient

TOPIC = b"thesis/e6614104032b5a2c/cmd"
TIMEOUT = 5


def client_on(sock: FakeSocket, cls=_Client, **kwargs):
    if cls is _Client:
        kwargs.setdefault("timeout_s", TIMEOUT)
        kwargs.setdefault("max_msg", 512)
    client = cls(client_id="e6614104032b5a2c", server="broker", **kwargs)
    client.sock = sock
    sock.settimeout(TIMEOUT)  # as connect(timeout=...) leaves it
    received: list = []
    client.set_callback(lambda topic, msg: received.append((topic, msg)))
    return client, received


# ---------------------------------------------------------------------
# The timeout survives receiving
# ---------------------------------------------------------------------


def test_upstream_loses_the_timeout_after_one_receive():
    sock = FakeSocket(puback(1))
    client, _ = client_on(sock, cls=MQTTClient)
    client.publish(TOPIC, b"x", qos=1)
    assert sock.timeout is None  # fully blocking from here on


def test_corrected_client_keeps_the_timeout():
    sock = FakeSocket(puback(1))
    client, _ = client_on(sock)
    client.publish(TOPIC, b"x", qos=1)
    assert sock.timeout == TIMEOUT


def test_check_msg_restores_the_timeout_too():
    sock = FakeSocket()
    client, _ = client_on(sock)
    assert client.check_msg() is None
    assert sock.timeout == TIMEOUT


def test_missing_puback_times_out_instead_of_hanging():
    # First publish is acknowledged, the second never is.
    sock = FakeSocket(puback(1))
    upstream, _ = client_on(sock, cls=MQTTClient)
    upstream.publish(TOPIC, b"x", qos=1)
    with pytest.raises(WouldHang):
        upstream.publish(TOPIC, b"y", qos=1)

    sock = FakeSocket(puback(1))
    client, _ = client_on(sock)
    client.publish(TOPIC, b"x", qos=1)
    with pytest.raises(OSError) as e:
        client.publish(TOPIC, b"y", qos=1)
    assert e.value.args[0] == errno.ETIMEDOUT


# ---------------------------------------------------------------------
# Receiving messages
# ---------------------------------------------------------------------


def test_qos1_message_reaches_callback_and_is_acknowledged():
    sock = FakeSocket(publish_packet(TOPIC, b'{"k":"cmd"}', qos=1, pid=0x1234))
    client, received = client_on(sock)
    assert client.check_msg() == 0x32
    assert received == [(TOPIC, b'{"k":"cmd"}')]
    assert bytes(sock.tx) == puback(0x1234)


def test_message_arriving_during_publish_is_delivered():
    """umqtt waits for the PUBACK through wait_msg, so a cmd can come first."""
    sock = FakeSocket(publish_packet(TOPIC, b"cmd", pid=9) + puback(1))
    client, received = client_on(sock)
    client.publish(TOPIC, b"line", qos=1)
    assert received == [(TOPIC, b"cmd")]


def test_oversized_message_is_discarded_unread_but_acknowledged():
    big = b"x" * 600
    sock = FakeSocket(
        publish_packet(TOPIC, big, pid=5) + publish_packet(TOPIC, b"next", pid=6)
    )
    client, received = client_on(sock, max_msg=512)
    client.check_msg()
    client.check_msg()
    assert received == [(TOPIC, None), (TOPIC, b"next")]
    assert bytes(sock.tx) == puback(5) + puback(6)


def test_message_at_the_limit_is_kept():
    payload = b"x" * 512
    sock = FakeSocket(publish_packet(TOPIC, payload))
    client, received = client_on(sock, max_msg=512)
    client.check_msg()
    assert received == [(TOPIC, payload)]


def test_overlong_topic_is_discarded():
    long_topic = b"t" * 200
    sock = FakeSocket(publish_packet(long_topic, b"x", pid=3))
    client, received = client_on(sock)
    client.check_msg()
    assert received == [(None, None)]
    assert bytes(sock.tx) == puback(3)


def test_pingresp_is_reported_and_stamps_rx(ticks):
    sock = FakeSocket(PINGRESP)
    client, _ = client_on(sock)
    ticks.advance(1234)
    assert client.check_msg() == 0xD0
    assert client.last_rx_ms == 1234


def test_every_received_packet_stamps_rx(ticks):
    sock = FakeSocket(puback(1))
    client, _ = client_on(sock)
    ticks.advance(500)
    client.publish(TOPIC, b"x", qos=1)
    assert client.last_rx_ms == 500


def test_nothing_waiting_does_not_stamp_rx(ticks):
    sock = FakeSocket()
    client, _ = client_on(sock)
    before = client.last_rx_ms
    ticks.advance(500)
    assert client.check_msg() is None
    assert client.last_rx_ms == before


def test_closed_connection_raises_oserror():
    class ClosedSocket(FakeSocket):
        def read(self, n):
            return b""

    client, _ = client_on(ClosedSocket())
    with pytest.raises(OSError):
        client.check_msg()
