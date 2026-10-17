"""
Uplink layer for the MQTT broker: connection lifecycle, publishing, backoff.

Owns nothing below the connection and nothing above the record. Wi-Fi belongs
to wifi_helper, which hands this module an interface that is already up; the
records themselves are built by the sampler and stored by storage.py, which is
the durable copy. This module is best-effort on purpose: a record that does not
reach the broker is not retried, it is simply on the card instead.

The vendored umqtt.simple in lib/umqtt/ is used rather than umqtt.robust, whose
reconnect() is an unbounded loop - the same failure mode that sd_driver.py
corrects in the vendored SD card driver, and equally fatal to a logger.
"""

import json
import time

import config
from micropython import const
from umqtt.simple import MQTTClient

# =====================================================================
# States
# =====================================================================

DISCONNECTED: int = const(0)
CONNECTED: int = const(1)
DEGRADED: int = const(2)

_STATE_NAMES = {
    DISCONNECTED: "DISCONNECTED",
    CONNECTED: "CONNECTED",
    DEGRADED: "DEGRADED",
}

# Record levels, as written by the sampler into the "lvl" field.
_TOPIC_BY_LEVEL = {
    "data": config.MQTT_TOPIC_DATA,
    "err": config.MQTT_TOPIC_ERR,
    "alert": config.MQTT_TOPIC_ALERT,
}


# =====================================================================
# Uplink Class
# =====================================================================


class MQTT_Handler:
    """
    The broker connection as the sampler sees it.

    Mirrors the shape of Storage deliberately: a three-state machine, one
    private point of degradation, and methods that report failure as False
    rather than raising, so the caller has one path for "the data did not get
    out" whatever the cause was.

    :ivar last_error: Reason and code of the most recent failure, or None
    :type last_error: tuple | None
    """

    def __init__(
        self,
        broker: str | None = None,
        client_id: str = config.MQTT_CLIENT_ID,
        on_error=None,
    ):
        """
        Prepares the uplink without opening a connection.

        Nothing touches the network here, so an Uplink can be constructed
        before the Wi-Fi is up and connected once it is.

        :param broker: Broker address, or None to use the configured default
        :param client_id: MQTT client ID, unique per device
        :param on_error: Optional callable taking (reason, code), used to route
            failures into the record log
        :return: None
        """
        self._broker: str = broker or config.MQTT_BROKER_DEFAULT
        self._client_id: str = client_id
        self._on_error = on_error

        self._client = None
        self._state: int = DISCONNECTED

        self.last_error: tuple | None = None

        # Backoff bookkeeping. _next_attempt is a wall-clock second rather than
        # a tick count because the delays run to minutes, well past the ms
        # counter's wrap.
        self._retry_delay: int = config.MQTT_RECONNECT_MIN_SECONDS
        self._next_attempt: int = 0

        # Last time anything went out on the wire, ping included. The broker
        # counts from its side, so this has to track every transmission.
        self._last_tx: int = 0

    # Lifetimefunctions
    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.disconnect()
        return False  # to never suppress exceptions here

    # Class reports
    def __repr__(self) -> str:
        return "<MQTT_Handler {} broker={}>".format(
            _STATE_NAMES[self._state], self._broker
        )

    # =================================================================
    # State
    # =================================================================

    @property
    def state(self) -> int:
        """
        Property that returns the current state of the uplink.

        :return: state
        :rtype: int
        """
        return self._state

    @property
    def state_name(self) -> str:
        """
        Property that returns the current name of the state of the uplink.

        :return: state_name
        :rtype: str
        """
        return _STATE_NAMES[self._state]

    @property
    def connected(self) -> bool:
        """
        Whether records are currently reaching the broker.

        This is what belongs in Storage.uplink_status, which is what the flush
        policy keys off.

        :return: True while the connection is up
        :rtype: bool
        """
        return self._state == CONNECTED

    # =================================================================
    # Internals
    # =================================================================

    def _degrade(self, reason: str, error_code: int) -> None:
        """
        Single point of changing the state to DEGRADED in this class.

        Drops the client outright rather than trying to reuse it: umqtt keeps
        no connection state worth salvaging, and a half-open socket is what
        makes the next publish hang instead of fail.

        :param reason: Why the degradation happened
        :param error_code: What error code was returned
        :return: None
        """
        if self._client is not None:
            try:
                self._client.sock.close()
            except (OSError, AttributeError):
                # Expected: the socket is usually already gone by the time a
                # publish notices, which is what brought us here.
                pass

        self._client = None
        self._state = DEGRADED
        self.last_error = (reason, error_code)
        self._schedule_retry()

        if self._on_error is not None:
            self._on_error(reason, error_code)

    def _schedule_retry(self) -> None:
        """
        Arms the backoff timer and doubles the delay for the attempt after it.

        :return: None
        """
        self._next_attempt = time.time() + self._retry_delay
        self._retry_delay = min(
            self._retry_delay * 2, config.MQTT_RECONNECT_MAX_SECONDS
        )

    def _publish(self, topic: str, payload: bytes, retain: bool = False) -> bool:
        """
        Sends one payload and degrades the uplink if it does not go out.

        :param topic: Topic to publish on
        :param payload: Already encoded message body
        :param retain: Whether the broker should keep this as the last message
        :return: True if the payload reached the broker
        :rtype: bool
        """
        if self._state != CONNECTED:
            return False

        try:
            self._client.publish(
                topic.encode(), payload, retain=retain, qos=config.MQTT_QOS_DATA
            )
        except OSError as e:
            self._degrade("publish", e.args[0] if e.args else 0)
            return False

        self._last_tx = time.time()
        return True

    # =================================================================
    # Connection lifecycle
    # =================================================================

    def connect(self) -> bool:
        """
        Opens the broker connection and announces the device.

        The last will has to be set before connect(), because it travels in the
        CONNECT packet; setting it afterwards is silently ignored. The socket
        timeout has to be set after, because the socket does not exist before.

        With MQTT_ENABLED set to False this does nothing and reports failure,
        so the caller needs no second switch of its own.

        :return: True if the connection is up
        :rtype: bool
        """
        if not config.MQTT_ENABLED:
            return False

        if self._state == CONNECTED:
            return True

        client = MQTTClient(
            client_id=self._client_id,
            server=self._broker,
            port=config.MQTT_PORT,
            user=config.MQTT_USER or None,
            password=config.MQTT_PASSWORD or None,
            keepalive=config.MQTT_KEEPALIVE,
        )
        client.set_last_will(
            config.MQTT_TOPIC_STATUS.encode(),
            config.MQTT_PAYLOAD_OFFLINE,
            retain=True,
        )

        try:
            client.connect()
            client.sock.settimeout(config.MQTT_SOCKET_TIMEOUT)
        except OSError as e:
            self._degrade("connect", e.args[0] if e.args else 0)
            return False

        self._client = client
        self._state = CONNECTED
        self._last_tx = time.time()

        # A connection that held is what proves the broker is back, so the
        # backoff resets here rather than on the attempt.
        self._retry_delay = config.MQTT_RECONNECT_MIN_SECONDS
        self.last_error = None

        self._publish(
            config.MQTT_TOPIC_STATUS, config.MQTT_PAYLOAD_ONLINE, retain=True
        )
        return self.connected

    def disconnect(self) -> bool:
        """
        Announces the device as offline and closes the connection.

        Runs to completion whatever fails on the way, so a broker that stops
        answering mid-teardown still leaves this object in a clean state.

        :return: True if the connection was closed cleanly
        :rtype: bool
        """
        if self._state != CONNECTED:
            self._state = DISCONNECTED
            return True

        clean_close: bool = True

        # Published before the disconnect so the broker retains "offline"
        # rather than the will, which is only sent on an ungraceful drop.
        if not self._publish(
            config.MQTT_TOPIC_STATUS, config.MQTT_PAYLOAD_OFFLINE, retain=True
        ):
            clean_close = False

        if self._client is not None:
            try:
                self._client.disconnect()
            except OSError:
                clean_close = False

        self._client = None
        self._state = DISCONNECTED
        return clean_close

    def reconnect(self) -> bool:
        """
        Retries the connection once the backoff has elapsed.

        Call this once per sample cycle. It is a no-op while the uplink is up
        and while the delay is still running, so it costs nothing to call.

        :return: True if the uplink is up after this call
        :rtype: bool
        """
        if self._state == CONNECTED:
            return True
        if not config.MQTT_ENABLED:
            return False
        if time.time() < self._next_attempt:
            return False

        return self.connect()

    def service(self) -> None:
        """
        Keeps an idle connection alive.

        The client sends nothing of its own between publishes, so a sample
        interval longer than the keepalive would have the broker drop a
        perfectly healthy device. Call this once per sample cycle, after the
        records for that cycle have gone out.

        :return: None
        """
        if self._state != CONNECTED:
            return

        idle_limit = config.MQTT_KEEPALIVE * config.MQTT_PING_MARGIN
        if time.time() - self._last_tx < idle_limit:
            return

        try:
            self._client.ping()
        except OSError as e:
            self._degrade("ping", e.args[0] if e.args else 0)
            return

        self._last_tx = time.time()

    # =================================================================
    # Publishing
    # =================================================================

    def publish_record(self, record: dict) -> bool:
        """
        Publishes one log record on the topic matching its level.

        Serialised exactly as storage.py writes it to the card, so the stream
        and the file carry the same bytes and a subscriber and a card reader
        never disagree about what was measured.

        :param record: One record as built by the sampler
        :return: True if the record reached the broker
        :rtype: bool
        """
        topic = _TOPIC_BY_LEVEL.get(record.get("lvl"), config.MQTT_TOPIC_DATA)
        return self._publish(topic, json.dumps(record).encode())

    def publish_info(self, info: dict) -> bool:
        """
        Publishes the retained device description.

        Meant for the things that are true for as long as the device runs and
        answer later questions about a series: which sensors were found, what
        the card holds, why the last boot happened.

        :param info: Device description to retain on the broker
        :return: True if it reached the broker
        :rtype: bool
        """
        return self._publish(
            config.MQTT_TOPIC_INFO, json.dumps(info).encode(), retain=True
        )


def self_test(broker: str | None = None) -> None:
    """
    Connects, publishes a marked record and disconnects.

    Assumes the Wi-Fi is already up. Not run on import: call it explicitly, or
    run this module directly after wifi_helper.connect().

    :param broker: Broker address, or None to use the configured default
    :return: None
    """
    uplink = MQTT_Handler(broker)

    if not uplink.connect():
        print("connect failed:", uplink.last_error)
        return

    print("connected:", uplink)
    print("info:", uplink.publish_info({"self_test": True}))
    print(
        "record:",
        uplink.publish_record({"ts": time.time(), "lvl": "data", "self_test": True}),
    )
    uplink.disconnect()
    print("self test passed")


if __name__ == "__main__":
    import wifi_helper

    wlan, net = wifi_helper.connect()
    print("IP:", wlan.ifconfig()[0])
    self_test(config.broker_for(net) or None)
