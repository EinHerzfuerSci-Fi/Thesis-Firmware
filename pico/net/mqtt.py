"""
Uplink to the MQTT broker: connection lifecycle, publishing, received commands.

Moves finished lines and received commands, nothing else. Records are built by
the record builder and stored by storage.py, which hands back the line it wrote;
publish() sends exactly those bytes, so the stream and the card never disagree.
Received commands are only queued here; the run logic parses and acts on them.
Wi-Fi belongs to net.wifi, which this module only asks through link_up.

Built on the vendored umqtt.simple, left unmodified in lib/umqtt/. Its defects
that a logger cannot live with are corrected in the _Client subclass below, the
same way drivers/sd.py corrects the vendored SD card driver. umqtt.robust is not
used: its reconnect() is an unbounded loop.

Four states. On the wire, in tele.mqtt.state and err.state, the Datenspec only
knows three, so TRYING_RECONNECT is reported as DEGRADED; the err reason tells
the two apart.
"""

import struct
import time

import config
from datenspec_const import (
    K_ACK,
    K_ALERT,
    K_DATA,
    K_ERR,
    K_INFO,
    K_LOG,
    K_RUN,
    K_TELE,
    QOS_ACK,
    QOS_ALERT,
    QOS_CMD,
    QOS_CMD_ALL,
    QOS_DATA,
    QOS_ERR,
    QOS_INFO,
    QOS_LOG,
    QOS_RUN,
    QOS_STATUS,
    QOS_TELE,
    RETAIN_ACK,
    RETAIN_ALERT,
    RETAIN_DATA,
    RETAIN_ERR,
    RETAIN_INFO,
    RETAIN_LOG,
    RETAIN_RUN,
    RETAIN_STATUS,
    RETAIN_TELE,
    STATE_CONNECTED,
    STATE_DEGRADED,
    STATE_DISCONNECTED,
    STATUS_OFFLINE,
    STATUS_ONLINE,
    T_ACK,
    T_ALERT,
    T_CMD,
    T_CMD_ALL,
    T_DATA,
    T_ERR,
    T_INFO,
    T_LOG,
    T_RUN,
    T_STATUS,
    T_TELE,
)
from micropython import const
from umqtt.simple import MQTTClient, MQTTException

# MicroPython-only; CPython's typeshed, which mypy reads for time, lacks them.
_ticks_ms = time.ticks_ms  # type: ignore[attr-defined]
_ticks_add = time.ticks_add  # type: ignore[attr-defined]
_ticks_diff = time.ticks_diff  # type: ignore[attr-defined]

# err.module for everything this file reports.
MODULE: str = "mqtt"

_ETIMEDOUT: int = const(110)

# What a broken connection can raise out of umqtt.simple. Beyond OSError and
# MQTTException it asserts on malformed packets, and a read that comes back
# short after the peer closed leaves it indexing into b"" or None.
_LINK_ERRORS = (OSError, MQTTException, AssertionError, IndexError, TypeError)

# CONNACK return codes that retrying cannot fix: unacceptable protocol version,
# client ID rejected, bad user name or password, not authorised. 3, "server
# unavailable", is the one transient refusal and is retried.
_CONNACK_PERMANENT = (1, 2, 4, 5)

# Longest topic a received message may have; ours is about 30 bytes.
_MAX_TOPIC: int = const(128)

# =====================================================================
# States
# =====================================================================

DISCONNECTED: int = const(0)
"""Not connected on purpose: before the first connect, after disconnect()."""
CONNECTED: int = const(1)
"""Session up, both command topics subscribed."""
TRYING_RECONNECT: int = const(2)
"""Lost or not up yet; reconnect() retries with backoff."""
DEGRADED: int = const(3)
"""Retrying cannot help; no automatic attempts until retry() or set_broker()."""

_STATE_DETAILS = {
    DISCONNECTED: "DISCONNECTED",
    CONNECTED: "CONNECTED",
    TRYING_RECONNECT: "TRYING_RECONNECT",
    DEGRADED: "DEGRADED",
}

# The wire values. The Datenspec enum has no fourth value, and adding one would
# break strict readers, so both failure states are DEGRADED on the wire.
_WIRE_NAMES = {
    DISCONNECTED: STATE_DISCONNECTED,
    CONNECTED: STATE_CONNECTED,
    TRYING_RECONNECT: STATE_DEGRADED,
    DEGRADED: STATE_DEGRADED,
}

# =====================================================================
# Error reporting
# =====================================================================


def print_error(module: str, reason: str, code: int, state: str | None) -> None:
    """
    Default on_error: prints the error and stores nothing.

    The uplink cannot build an err record itself, it has no dev, boot or seq.
    Until errors.ErrorReporter is passed as on_error, errors only reach the
    console.

    :param module: err.module, always "mqtt" from this file
    :param reason: err.reason
    :param code: err.code: an errno, a CONNACK or SUBACK code, or -1
    :param state: err.state, the wire name of the state at the time
    :return: None
    """
    print("err {} {} {} {}".format(module, reason, code, state))


def _code(e) -> int:
    """err.code for an exception from umqtt: its first int argument, else -1."""
    if e.args and isinstance(e.args[0], int):
        return e.args[0]
    return -1


# =====================================================================
# umqtt.simple, corrected
# =====================================================================


class _Client(MQTTClient):
    """
    umqtt.simple with its socket timeout kept and its receive bounded.

    Three corrections, all in wait_msg(), which every receive goes through:
    check_msg(), the PUBACK wait of a QoS 1 publish and the SUBACK wait of
    subscribe() all call it.

    - Upstream calls setblocking(True) after the first byte, which on
      MicroPython is settimeout(None): from the first QoS 1 publish on, every
      socket operation could wait forever. The timeout is set again instead.
    - Every received packet stamps last_rx_ms, which the liveness check needs.
    - A message above max_msg, or with a topic above _MAX_TOPIC, is read and
      discarded in chunks instead of being allocated whole. It is still
      acknowledged, so the broker does not send it again, and the callback gets
      None as its payload.

    PINGRESP returns 0xD0 instead of None, so check_msg() callers can tell
    "nothing waiting" from "a ping answer". Upstream's own loops only compare
    against PUBACK and SUBACK, so they are not affected.
    """

    def __init__(self, *args, timeout_s: float = 5, max_msg: int = 512, **kwargs):
        """
        Same arguments as MQTTClient, plus the two bounds.

        :param timeout_s: Socket timeout restored after every receive
        :param max_msg: Largest payload that is read into memory
        """
        super().__init__(*args, **kwargs)
        self.timeout_s = timeout_s
        self.max_msg = max_msg
        self.last_rx_ms: int = _ticks_ms()

    def _discard(self, n: int) -> None:
        """Reads and drops n bytes in small chunks."""
        while n > 0:
            chunk = self.sock.read(min(n, 64))
            if not chunk:
                raise OSError(-1)
            n -= len(chunk)

    def wait_msg(self):
        """Upstream wait_msg with the three corrections in the class docstring."""
        res = self.sock.read(1)
        # Upstream: self.sock.setblocking(True), which drops the timeout.
        self.sock.settimeout(self.timeout_s)
        if res is None:
            return None
        if res == b"":
            raise OSError(-1)
        self.last_rx_ms = _ticks_ms()
        if res == b"\xd0":  # PINGRESP
            sz = self.sock.read(1)[0]
            assert sz == 0
            return 0xD0
        op = res[0]
        if op & 0xF0 != 0x30:
            return op
        sz = self._recv_len()
        topic_len = self.sock.read(2)
        topic_len = (topic_len[0] << 8) | topic_len[1]
        if topic_len > _MAX_TOPIC:
            self._discard(topic_len)
            topic = None
        else:
            topic = self.sock.read(topic_len)
        sz -= topic_len + 2
        if op & 6:
            pid = self.sock.read(2)
            pid = pid[0] << 8 | pid[1]
            sz -= 2
        if topic is None or sz > self.max_msg:
            self._discard(sz)
            msg = None
        else:
            msg = self.sock.read(sz)
        self.cb(topic, msg)
        if op & 6 == 2:
            pkt = bytearray(b"\x40\x02\0\0")
            struct.pack_into("!H", pkt, 2, pid)
            self.sock.write(pkt)
        elif op & 6 == 4:
            assert 0
        return op


# =====================================================================
# Uplink Class
# =====================================================================


class MQTT_Handler:
    """
    The broker connection as the main loop sees it.

    Usage: connect() once after the Wi-Fi is up, then once per cycle
    reconnect(), service(), take_cmd() until None, and publish() for every
    line Storage returns. Methods report failure as False and never raise on a
    network or broker failure.
    """

    def __init__(
        self,
        device_id: str = config.DEVICE_ID,
        broker: str | None = None,
        on_error=print_error,
        link_up=None,
        client_factory=_Client,
    ):
        """
        Prepares the uplink without touching the network.

        :param device_id: The 16-hex dev; fills {device_id} in every topic and
            is the MQTT client ID
        :param broker: Broker address, or None for MQTT_BROKER_DEFAULT
        :param on_error: Called as on_error(module, reason, code, state). Same
            contract as Storage's: the receiver builds the err record and may
            publish it from inside the call.
        :param link_up: Callable returning whether the WLAN is associated, or
            None to always try. While it returns False no attempt is made, so
            a Wi-Fi outage costs no socket timeouts.
        :param client_factory: Builds the client; the tests pass a fake
        """
        self._device_id: str = device_id
        self._broker: str = broker or config.MQTT_BROKER_DEFAULT
        self._on_error = on_error
        self._link_up = link_up
        self._client_factory = client_factory

        self._client: _Client | None = None
        self._state: int = DISCONNECTED
        self._ever_connected: bool = False

        # Topics are built once, as bytes, so publish() allocates none.
        def topic(template: str) -> bytes:
            return template.format(device_id=device_id).encode()

        self._routes: dict = {
            K_DATA: (topic(T_DATA), QOS_DATA, RETAIN_DATA),
            K_TELE: (topic(T_TELE), QOS_TELE, RETAIN_TELE),
            K_ERR: (topic(T_ERR), QOS_ERR, RETAIN_ERR),
            K_LOG: (topic(T_LOG), QOS_LOG, RETAIN_LOG),
            K_INFO: (topic(T_INFO), QOS_INFO, RETAIN_INFO),
            K_RUN: (topic(T_RUN), QOS_RUN, RETAIN_RUN),
            K_ACK: (topic(T_ACK), QOS_ACK, RETAIN_ACK),
        }
        self._t_status: bytes = topic(T_STATUS)
        self._t_cmd: bytes = topic(T_CMD)
        self._t_cmd_all: bytes = T_CMD_ALL.encode()
        self._alert_topics: dict = {}

        # Retained cache: the last line per retained topic, re-sent on every
        # connect. Filled even while offline, so a state change the broker
        # missed is retained once it is back. info goes first on re-send.
        self._retained_info: bytes | None = None
        self._retained_alerts: dict = {}

        # Received commands, raw, oldest first, bounded in bytes.
        self._cmd_queue: list = []
        self._cmd_bytes: int = 0
        self._cmd_dropped: int = 0

        # Errors noted inside the message callback. It can run inside a QoS 1
        # publish, where reporting would mean publishing inside a publish, so
        # they are reported at the end of service() instead.
        self._pending: list = []

        # Counters for tele.mqtt.
        self._reconnects: int = 0
        self._pub_ok: int = 0
        self._pub_fail: int = 0

        # Backoff, on ticks: the longest delay is 300 s, far inside the
        # 6.2 days that ticks_diff compares correctly.
        self._retry_delay_s: int = config.MQTT_RECONNECT_MIN_SECONDS
        self._next_attempt_ms: int = _ticks_ms()

        # Last transmission, ping included: the broker counts from its side.
        self._last_tx_ms: int = _ticks_ms()
        # When the idle ping went out, or None while none is outstanding.
        self._ping_sent_ms: int | None = None

        self._last_err: str | None = None
        self._reporting: bool = False
        self._errors_suppressed: int = 0

    # Lifecycle functions
    def __enter__(self):
        """Connects; a failed connect still enters, in TRYING_RECONNECT."""
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb):
        """Disconnects, whatever happened inside the block."""
        self.disconnect()
        return False  # to never suppress exceptions here

    def __repr__(self) -> str:
        """Shows the internal state and the broker."""
        return "<MQTT_Handler {} broker={}>".format(self.state_detail, self._broker)

    # =================================================================
    # State
    # =================================================================

    @property
    def state(self) -> int:
        """The internal state, one of the four constants."""
        return self._state

    @property
    def state_name(self) -> str:
        """
        The state as its Datenspec wire value, for tele.mqtt and err.state.

        TRYING_RECONNECT and DEGRADED both read DEGRADED here.
        """
        return _WIRE_NAMES[self._state]

    @property
    def state_detail(self) -> str:
        """The internal state's own name, for the console and the tests."""
        return _STATE_DETAILS[self._state]

    @property
    def connected(self) -> bool:
        """Whether lines currently reach the broker; for Storage.uplink_status."""
        return self._state == CONNECTED

    @property
    def errors_suppressed(self) -> int:
        """Errors not reported because they happened inside on_error."""
        return self._errors_suppressed

    @property
    def cmd_dropped(self) -> int:
        """Commands dropped because the queue was full, since boot."""
        return self._cmd_dropped

    def tele_mqtt(self) -> dict:
        """
        The tele.mqtt group. Never None: the state is the information.

        pub_ok + pub_fail is the number of lines handed to publish(); status
        messages and retained re-sends are not counted.
        """
        return {
            "state": self.state_name,
            "reconnects": self._reconnects,
            "pub_ok": self._pub_ok,
            "pub_fail": self._pub_fail,
        }

    # =================================================================
    # Internals
    # =================================================================

    def _report_error(self, reason: str, error_code: int) -> None:
        """
        Hands one error to on_error, with the same rules as Storage.

        Only the first of a run of identical errors is passed on; a successful
        connect starts a new run. An error raised while the receiver handles
        one is counted, not reported. An exception from the receiver is
        printed and swallowed.

        :param reason: err.reason
        :param error_code: err.code
        :return: None
        """
        error_key = "{}:{}".format(reason, error_code)
        if self._last_err == error_key:
            return
        self._last_err = error_key

        if self._reporting:
            self._errors_suppressed += 1
            return

        self._reporting = True
        try:
            self._on_error(MODULE, reason, error_code, self.state_name)
        except Exception as e:  # noqa: BLE001
            print("mqtt: on_error failed:", repr(e))
        finally:
            self._reporting = False

    def _fail(self, reason: str, error_code: int, permanent: bool = False) -> None:
        """
        Single point of losing the connection.

        Drops the client outright rather than reusing it: umqtt keeps no state
        worth salvaging, and a half-open socket is what makes the next publish
        hang instead of fail.

        :param reason: err.reason
        :param error_code: err.code
        :param permanent: True if retrying cannot help; the state is then
            DEGRADED and no retry is scheduled
        :return: None
        """
        if self._client is not None:
            try:
                self._client.sock.close()
            except (OSError, AttributeError):
                # Expected: the socket is usually already gone by now.
                pass
        self._client = None
        self._ping_sent_ms = None

        if permanent:
            self._state = DEGRADED
        else:
            self._state = TRYING_RECONNECT
            self._schedule_retry()

        self._report_error(reason, error_code)

    def _schedule_retry(self) -> None:
        """Arms the backoff timer and doubles the delay for the attempt after."""
        self._next_attempt_ms = _ticks_add(_ticks_ms(), self._retry_delay_s * 1000)
        self._retry_delay_s = min(
            self._retry_delay_s * 2, config.MQTT_RECONNECT_MAX_SECONDS
        )

    def _retry_due(self) -> bool:
        return _ticks_diff(self._next_attempt_ms, _ticks_ms()) <= 0

    def _cli(self) -> _Client:
        """
        The current client, for every call on it.

        Raises OSError rather than letting None through: every caller already
        treats a link error as a lost connection, while an AttributeError on
        None would escape all of them.

        :return: The connected client
        :rtype: _Client
        :raises OSError: If there is no client
        """
        if self._client is None:
            raise OSError(-1, "no client")
        return self._client

    def _send(self, topic: bytes, payload: bytes, retain: bool, qos: int, reason: str):
        """
        Sends one payload; loses the connection if it does not go out.

        :return: True if it reached the broker
        :rtype: bool
        """
        try:
            self._cli().publish(topic, payload, retain=retain, qos=qos)
        except _LINK_ERRORS as e:
            self._fail(reason, _code(e))
            return False
        self._last_tx_ms = _ticks_ms()
        return True

    def _on_message(self, topic, msg) -> None:
        """
        Umqtt's callback. Only queues and notes; never acts or reports.

        It can run inside any publish or subscribe, because umqtt waits for
        their acknowledgements through the same receive path.
        """
        if topic not in (self._t_cmd, self._t_cmd_all):
            return  # not subscribed to; nothing to do with it
        if msg is None:
            self._pending.append(("cmd_too_large", 0))
        elif self._cmd_bytes + len(msg) > config.MQTT_CMD_QUEUE_BYTES:
            self._cmd_dropped += 1
            self._pending.append(("cmd_queue_full", self._cmd_dropped))
        else:
            self._cmd_queue.append(msg)
            self._cmd_bytes += len(msg)

    def _report_pending(self) -> None:
        pending = self._pending
        self._pending = []
        for reason, code in pending:
            self._report_error(reason, code)

    def _alert_topic(self, alarm_id: str) -> bytes:
        topic = self._alert_topics.get(alarm_id)
        if topic is None:
            topic = T_ALERT.format(
                device_id=self._device_id, alarm_id=alarm_id
            ).encode()
            self._alert_topics[alarm_id] = topic
        return topic

    # =================================================================
    # Connection lifecycle
    # =================================================================

    def connect(self) -> bool:
        """
        Opens the session, subscribes, announces the device, re-sends the cache.

        The order matters. The callback is set before subscribing, because a
        message can arrive while the SUBACK is awaited. The last will travels in
        the CONNECT packet and has to be set before it. "online" goes out before
        the cache, so a subscriber learns the device is alive before reading
        the state it reports.

        Does nothing while DEGRADED (see retry()), with MQTT_ENABLED off, or
        while link_up() says the WLAN is down; the last leaves the state at
        TRYING_RECONNECT without an error, as a Wi-Fi outage is not a broker
        failure.

        :return: True if CONNECTED afterwards
        :rtype: bool
        """
        if not config.MQTT_ENABLED:
            self._state = DISCONNECTED
            return False
        if self._state == CONNECTED:
            return True
        if self._state == DEGRADED:
            return False
        if self._link_up is not None and not self._link_up():
            self._state = TRYING_RECONNECT
            return False

        client = self._client_factory(
            client_id=self._device_id,
            server=self._broker,
            port=config.MQTT_PORT,
            user=self._device_id,
            # An empty string, never None: umqtt sends the password whenever
            # a user is set and would fail on len(None) with a TypeError
            # that reads like a lost connection. An empty password gets the
            # broker's refusal instead, which is the real answer.
            password=config.MQTT_PASSWORD,
            keepalive=config.MQTT_KEEPALIVE,
            timeout_s=config.MQTT_SOCKET_TIMEOUT,
            max_msg=config.MQTT_CMD_QUEUE_BYTES,
        )
        client.set_callback(self._on_message)
        client.set_last_will(
            self._t_status,
            STATUS_OFFLINE.encode(),
            retain=RETAIN_STATUS,
            qos=QOS_STATUS,
        )
        self._client = client

        step = "connect"
        try:
            client.connect(clean_session=True, timeout=config.MQTT_SOCKET_TIMEOUT)
            step = "subscribe"
            client.subscribe(self._t_cmd, qos=QOS_CMD)
            client.subscribe(self._t_cmd_all, qos=QOS_CMD_ALL)
        except MQTTException as e:
            # CONNACK refusal or SUBACK 0x80: the broker answered and said no.
            code = _code(e)
            if step == "connect":
                self._fail("connect_refused", code, code in _CONNACK_PERMANENT)
            else:
                self._fail("subscribe", code, permanent=True)
            return False
        except _LINK_ERRORS as e:
            self._fail(step, _code(e))
            return False

        if self._ever_connected:
            self._reconnects += 1
        self._ever_connected = True
        self._state = CONNECTED
        self._retry_delay_s = config.MQTT_RECONNECT_MIN_SECONDS
        self._last_err = None
        now = _ticks_ms()
        self._last_tx_ms = now
        self._ping_sent_ms = None
        client.last_rx_ms = now

        online: bytes = STATUS_ONLINE.encode()
        status: bytes = self._t_status
        if not self._send(status, online, RETAIN_STATUS, QOS_STATUS, "announce"):
            return False

        if self._retained_info is not None:
            topic, qos, retain = self._routes[K_INFO]
            if not self._send(topic, self._retained_info, retain, qos, "publish"):
                return False
        for alarm_id in self._retained_alerts:
            if not self._send(
                self._alert_topic(alarm_id),
                self._retained_alerts[alarm_id],
                RETAIN_ALERT,
                QOS_ALERT,
                "publish",
            ):
                return False

        return True

    def disconnect(self) -> bool:
        """
        Announces the device as offline and closes the session.

        Runs to completion whatever fails on the way. Afterwards the state is
        DISCONNECTED and reconnect() leaves it alone; connect() starts again.

        :return: True if the session was closed cleanly
        :rtype: bool
        """
        if self._state != CONNECTED:
            self._client = None
            self._state = DISCONNECTED
            return True

        clean_close: bool = True
        client = self._cli()
        # Published before the disconnect so the broker retains "offline"
        # rather than the will, which is only sent on an ungraceful drop.
        try:
            client.publish(
                self._t_status,
                STATUS_OFFLINE.encode(),
                retain=RETAIN_STATUS,
                qos=QOS_STATUS,
            )
            client.disconnect()
        except _LINK_ERRORS:
            clean_close = False
            try:
                client.sock.close()
            except (OSError, AttributeError):
                pass

        self._client = None
        self._state = DISCONNECTED
        self._ping_sent_ms = None
        return clean_close

    def reconnect(self) -> bool:
        """
        Retries the connection once the backoff has elapsed.

        Call this once per cycle. It only acts in TRYING_RECONNECT; it is a
        no-op while connected, while the delay runs, while the WLAN is down,
        while DEGRADED and after a deliberate disconnect().

        :return: True if CONNECTED after this call
        :rtype: bool
        """
        if self._state == CONNECTED:
            return True
        if self._state != TRYING_RECONNECT or not self._retry_due():
            return False
        return self.connect()

    def retry(self) -> None:
        """
        Leaves DEGRADED or skips the running backoff; the next reconnect() tries.

        For after the configuration was fixed, e.g. new credentials. Also starts
        a new run of errors, so the same refusal is reported again.

        :return: None
        """
        if self._state == CONNECTED:
            return
        self._state = TRYING_RECONNECT
        self._retry_delay_s = config.MQTT_RECONNECT_MIN_SECONDS
        self._next_attempt_ms = _ticks_ms()
        self._last_err = None

    def set_broker(self, broker: str) -> None:
        """
        Switches to another broker, e.g. after joining another network.

        net.wifi knows a broker per network, and a refusal from one broker
        says nothing about the next, so this also leaves DEGRADED.

        :param broker: The new broker address
        :return: None
        """
        if broker == self._broker and self._state != DEGRADED:
            return
        if self._state == CONNECTED:
            self.disconnect()
        self._broker = broker
        self.retry()

    def service(self) -> None:
        """
        Fetches received messages, checks liveness, keeps an idle session alive.

        Call this once per cycle. The order matters: received messages are
        fetched first, so a PINGRESP that is already waiting in the socket is
        seen before the liveness check could count it as missing.

        :return: None
        """
        if self._state == CONNECTED:
            self._receive()
        if self._state == CONNECTED:
            self._check_liveness()
        if self._state == CONNECTED:
            self._ping_if_idle()
        self._report_pending()

    def _receive(self) -> None:
        for _ in range(config.MQTT_RX_PER_CYCLE):
            try:
                op = self._cli().check_msg()
            except _LINK_ERRORS as e:
                self._fail("recv", _code(e))
                return
            if op is None:
                return

    def _check_liveness(self) -> None:
        """
        Something has to arrive within MQTT_PING_RESPONSE_MS of an idle ping.

        Catches a half-open connection (access point rebooted, NAT entry gone,
        broker lost power) without any blocking call: the socket still accepts
        writes, but nothing ever comes back.
        """
        if self._ping_sent_ms is None:
            return
        if _ticks_diff(self._cli().last_rx_ms, self._ping_sent_ms) >= 0:
            self._ping_sent_ms = None  # answered
            return
        if _ticks_diff(_ticks_ms(), self._ping_sent_ms) >= config.MQTT_PING_RESPONSE_MS:
            self._fail("liveness", _ETIMEDOUT)

    def _ping_if_idle(self) -> None:
        """
        Pings after MQTT_PING_MARGIN of the keepalive without transmitting.

        The client sends nothing of its own between publishes, so a quiet
        device would otherwise be dropped by the broker as dead.
        """
        if self._ping_sent_ms is not None:
            return
        idle_ms = config.MQTT_KEEPALIVE * config.MQTT_PING_MARGIN * 1000
        now = _ticks_ms()
        if _ticks_diff(now, self._last_tx_ms) < idle_ms:
            return
        try:
            self._cli().ping()
        except _LINK_ERRORS as e:
            self._fail("ping", _code(e))
            return
        self._last_tx_ms = now
        self._ping_sent_ms = now

    # =================================================================
    # Publishing and receiving
    # =================================================================

    def publish(self, k: str, line: str, alarm_id: str | None = None) -> bool:
        """
        Publishes one line, as Storage.write_record returned it, on its topic.

        Topic, QoS and retain come from datenspec_const by k. Lines for a
        retained topic (info, alert) are cached first, even while offline, and
        re-sent on the next connect, so a state change the broker missed is
        still retained on it afterwards.

        :param k: The record kind of the line
        :param line: The serialised record, exactly as stored
        :param alarm_id: The alert's id, required for k == "alert"
        :return: True if the line reached the broker
        :rtype: bool
        """
        payload: bytes = line.encode()

        if k == K_ALERT:
            if alarm_id is None:
                self._pub_fail += 1
                self._report_error("alert_without_id", 0)
                return False
            topic, qos, retain = self._alert_topic(alarm_id), QOS_ALERT, RETAIN_ALERT
            self._retained_alerts[alarm_id] = payload
        else:
            route = self._routes.get(k)
            if route is None:
                self._pub_fail += 1
                self._report_error("unknown_kind", 0)
                return False
            topic, qos, retain = route
            if k == K_INFO:
                self._retained_info = payload

        if self._state != CONNECTED:
            self._pub_fail += 1
            return False

        if self._send(topic, payload, retain, qos, "publish"):
            self._pub_ok += 1
            return True
        self._pub_fail += 1
        return False

    def take_cmd(self) -> bytes | None:
        """
        The oldest received command payload, raw, or None if none is waiting.

        :return: The payload as received on a cmd topic
        :rtype: bytes | None
        """
        if not self._cmd_queue:
            return None
        msg = self._cmd_queue.pop(0)
        self._cmd_bytes -= len(msg)
        return msg


def self_test(broker: str | None = None) -> None:
    """
    Connects, publishes a marked log line and disconnects.

    Assumes the Wi-Fi is already up. Not run on import: call it explicitly, or
    run this module directly after net.wifi.connect().

    :param broker: Broker address, or None to use the configured default
    :return: None
    """
    uplink = MQTT_Handler(broker=broker)

    if not uplink.connect():
        print("connect failed:", uplink)
        return

    print("connected:", uplink)
    print("log:", uplink.publish(K_LOG, '{"self_test":true}'))
    uplink.service()
    print("tele.mqtt:", uplink.tele_mqtt())
    uplink.disconnect()
    print("self test passed")


if __name__ == "__main__":
    from net import wifi

    wlan, net = wifi.connect()
    print("IP:", wlan.ifconfig()[0])
    self_test(config.broker_for(net) or None)
