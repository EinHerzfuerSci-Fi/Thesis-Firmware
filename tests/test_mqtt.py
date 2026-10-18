import json
from pathlib import Path

import config
import datenspec_const as dc
import pytest
from datenspec.models import parse_record
from fake_mqtt import FakeClient
from net import mqtt as mqtt_helper
from net.mqtt import (
    CONNECTED,
    DEGRADED,
    DISCONNECTED,
    TRYING_RECONNECT,
    MQTT_Handler,
)
from umqtt.simple import MQTTException

DEV = "e6614104032b5a2c"
REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = REPO_ROOT / "Thesis-Datenspec" / "examples" / "valid"


def topic(template: str, **kw) -> bytes:
    return template.format(device_id=DEV, **kw).encode()


class ErrorLog:
    def __init__(self):
        self.calls: list[tuple] = []

    def __call__(self, module, reason, code, state):
        self.calls.append((module, reason, code, state))

    @property
    def reasons(self) -> list[str]:
        return [c[1] for c in self.calls]


@pytest.fixture
def errors():
    return ErrorLog()


@pytest.fixture
def link():
    return {"up": True}


@pytest.fixture
def clients():
    FakeClient.instances = []
    return FakeClient.instances


@pytest.fixture
def setup(errors, link, clients):
    """
    A handler on fake clients. setup.next lets a test arm the client that the
    next connect() will create, before it exists.
    """

    class Setup:
        arm: list = []

    def factory(**kwargs):
        client = FakeClient(**kwargs)
        for configure in Setup.arm:
            configure(client)
        Setup.arm = []
        return client

    Setup.mqtt = MQTT_Handler(
        device_id=DEV, broker="broker", on_error=errors,
        link_up=lambda: link["up"], client_factory=factory,
    )
    return Setup


@pytest.fixture
def mqtt(setup):
    return setup.mqtt


def arm(setup, **failures):
    """Makes the client of the next connect() fail as given."""
    setup.arm.append(lambda c: c.__dict__.update(failures))


def current(clients) -> FakeClient:
    return clients[-1]


# ---------------------------------------------------------------------
# Topics, QoS and retain come from the spec
# ---------------------------------------------------------------------

ROUTES = [
    ("data", dc.T_DATA, dc.QOS_DATA, dc.RETAIN_DATA),
    ("tele", dc.T_TELE, dc.QOS_TELE, dc.RETAIN_TELE),
    ("err", dc.T_ERR, dc.QOS_ERR, dc.RETAIN_ERR),
    ("log", dc.T_LOG, dc.QOS_LOG, dc.RETAIN_LOG),
    ("info", dc.T_INFO, dc.QOS_INFO, dc.RETAIN_INFO),
    ("run", dc.T_RUN, dc.QOS_RUN, dc.RETAIN_RUN),
    ("ack", dc.T_ACK, dc.QOS_ACK, dc.RETAIN_ACK),
]


@pytest.mark.parametrize("k,template,qos,retain", ROUTES)
def test_each_kind_goes_to_its_spec_topic(mqtt, clients, k, template, qos, retain):
    mqtt.connect()
    assert mqtt.publish(k, '{"x":1}') is True
    assert current(clients).published[-1] == (topic(template), b'{"x":1}', retain, qos)


def test_alert_goes_to_its_own_retained_topic(mqtt, clients):
    mqtt.connect()
    mqtt.publish("alert", '{"id":"temp_high"}', alarm_id="temp_high")
    assert current(clients).published[-1] == (
        topic(dc.T_ALERT, alarm_id="temp_high"),
        b'{"id":"temp_high"}',
        dc.RETAIN_ALERT,
        dc.QOS_ALERT,
    )


def test_line_goes_out_byte_for_byte(mqtt, clients):
    line = (EXAMPLES / "data.jsonl").read_text().splitlines()[0]
    mqtt.connect()
    mqtt.publish("data", line)
    assert current(clients).published[-1][1] == line.encode()


def test_unknown_kind_and_alert_without_id_are_refused(mqtt, errors):
    mqtt.connect()
    assert mqtt.publish("nope", "{}") is False
    assert mqtt.publish("alert", "{}") is False
    assert errors.reasons == ["unknown_kind", "alert_without_id"]
    assert mqtt.tele_mqtt()["pub_fail"] == 2


# ---------------------------------------------------------------------
# connect: order, will, subscriptions, announcement
# ---------------------------------------------------------------------


def test_connect_sets_callback_and_will_before_connecting(mqtt, clients):
    assert mqtt.connect() is True
    c = current(clients)
    assert c.calls[:3] == ["set_callback", "set_last_will", "connect"]
    assert c.will == (topic(dc.T_STATUS), b"offline", True, dc.QOS_STATUS)
    assert c.connected_with == {
        "clean_session": True,
        "timeout": config.MQTT_SOCKET_TIMEOUT,
    }


def test_client_gets_device_id_and_bounds(mqtt, clients):
    mqtt.connect()
    kw = current(clients).kwargs
    assert kw["client_id"] == DEV
    assert kw["user"] == DEV
    assert kw["timeout_s"] == config.MQTT_SOCKET_TIMEOUT
    assert kw["max_msg"] == config.MQTT_CMD_QUEUE_BYTES


def test_connect_subscribes_both_cmd_topics(mqtt, clients):
    mqtt.connect()
    assert current(clients).subscribed == [
        (topic(dc.T_CMD), dc.QOS_CMD),
        (dc.T_CMD_ALL.encode(), dc.QOS_CMD_ALL),
    ]


def test_connect_announces_online_retained(mqtt, clients):
    mqtt.connect()
    assert current(clients).published[0] == (
        topic(dc.T_STATUS), b"online", True, dc.QOS_STATUS
    )


def test_every_reconnect_subscribes_again(mqtt, clients):
    mqtt.connect()
    current(clients).fail_publish = OSError(104)
    mqtt.publish("data", "{}")
    mqtt.retry()
    mqtt.reconnect()
    assert len(clients) == 2
    assert len(current(clients).subscribed) == 2


# ---------------------------------------------------------------------
# States
# ---------------------------------------------------------------------


def test_starts_disconnected_and_reconnect_alone_does_nothing(mqtt, clients):
    assert mqtt.state == DISCONNECTED
    assert mqtt.reconnect() is False
    assert clients == []


def test_link_down_makes_no_attempt_and_reports_nothing(mqtt, clients, link, errors):
    link["up"] = False
    assert mqtt.connect() is False
    assert mqtt.state == TRYING_RECONNECT
    assert clients == []
    assert errors.calls == []
    link["up"] = True
    assert mqtt.reconnect() is True


@pytest.mark.parametrize(
    "failure,reason,code",
    [
        (OSError(113), "connect", 113),
        (MQTTException(3), "connect_refused", 3),  # server unavailable
        (MQTTException(-1), "connect_refused", -1),  # malformed CONNACK
        (AssertionError(), "connect", -1),
    ],
)
def test_transient_connect_failures_retry(setup, mqtt, errors, failure, reason, code):
    arm(setup, fail_connect=failure)
    assert mqtt.connect() is False
    assert mqtt.state == TRYING_RECONNECT
    assert errors.calls == [("mqtt", reason, code, "DEGRADED")]


@pytest.mark.parametrize("code", [1, 2, 4, 5])
def test_permanent_refusals_degrade_and_stop_trying(setup, mqtt, clients, ticks, code):
    arm(setup, fail_connect=MQTTException(code))
    mqtt.connect()
    assert mqtt.state == DEGRADED
    ticks.advance(10 * 60 * 1000)
    assert mqtt.reconnect() is False
    assert len(clients) == 1  # no further attempt


def test_refused_subscription_degrades(setup, mqtt, errors):
    arm(setup, fail_subscribe=MQTTException(0x80))
    mqtt.connect()
    assert mqtt.state == DEGRADED
    assert errors.reasons == ["subscribe"]


def test_retry_leaves_degraded(setup, mqtt, errors):
    arm(setup, fail_connect=MQTTException(4))
    mqtt.connect()
    mqtt.retry()
    assert mqtt.state == TRYING_RECONNECT
    assert mqtt.reconnect() is True


def test_retry_starts_a_new_error_series(setup, mqtt, errors):
    arm(setup, fail_connect=MQTTException(4))
    mqtt.connect()
    mqtt.retry()
    arm(setup, fail_connect=MQTTException(4))
    mqtt.reconnect()
    assert errors.reasons == ["connect_refused", "connect_refused"]


def test_set_broker_leaves_degraded_and_uses_the_new_broker(setup, mqtt, clients):
    arm(setup, fail_connect=MQTTException(5))
    mqtt.connect()
    mqtt.set_broker("other")
    assert mqtt.reconnect() is True
    assert current(clients).kwargs["server"] == "other"


def test_set_broker_while_connected_disconnects_first(mqtt, clients):
    mqtt.connect()
    first = current(clients)
    mqtt.set_broker("other")
    assert first.disconnected
    assert mqtt.reconnect() is True
    assert current(clients).kwargs["server"] == "other"


def test_same_broker_is_a_no_op(mqtt, clients):
    mqtt.connect()
    mqtt.set_broker("broker")
    assert mqtt.state == CONNECTED
    assert len(clients) == 1


def test_wire_names(setup, mqtt):
    assert mqtt.state_name == "DISCONNECTED"
    mqtt.connect()
    assert mqtt.state_name == "CONNECTED"
    current_client = FakeClient.instances[-1]
    current_client.fail_publish = OSError(104)
    mqtt.publish("data", "{}")
    assert (mqtt.state_detail, mqtt.state_name) == ("TRYING_RECONNECT", "DEGRADED")
    mqtt.retry()
    arm(setup, fail_connect=MQTTException(4))
    mqtt.reconnect()
    assert (mqtt.state_detail, mqtt.state_name) == ("DEGRADED", "DEGRADED")


def test_mqtt_disabled(mqtt, clients, monkeypatch):
    monkeypatch.setattr(config, "MQTT_ENABLED", False)
    assert mqtt.connect() is False
    assert mqtt.state == DISCONNECTED
    assert clients == []


# ---------------------------------------------------------------------
# Backoff on ticks
# ---------------------------------------------------------------------


def test_backoff_doubles_up_to_the_maximum(setup, mqtt, clients, ticks):
    arm(setup, fail_connect=OSError(113))
    mqtt.connect()
    waits = []
    for _ in range(9):
        waited = 0
        while True:
            arm(setup, fail_connect=OSError(113))
            if mqtt.reconnect() is False and len(clients) == len(waits) + 1:
                ticks.advance(1000)
                waited += 1000
                continue
            break
        waits.append(waited // 1000)
    assert waits == [5, 10, 20, 40, 80, 160, 300, 300, 300]


def test_backoff_survives_the_tick_wrap(setup, mqtt, clients, ticks):
    ticks.now = ticks.PERIOD - 1000
    arm(setup, fail_connect=OSError(113))
    mqtt.connect()
    ticks.advance(4999)
    assert mqtt.reconnect() is False
    ticks.advance(1)
    assert ticks.ticks_ms() < 5000  # wrapped
    assert mqtt.reconnect() is True


def test_successful_connect_resets_the_backoff(setup, mqtt, clients, ticks):
    arm(setup, fail_connect=OSError(113))
    mqtt.connect()
    ticks.advance(5000)
    mqtt.reconnect()  # succeeds
    current(clients).fail_publish = OSError(104)
    mqtt.publish("data", "{}")
    ticks.advance(4999)
    assert mqtt.reconnect() is False
    ticks.advance(1)
    assert mqtt.reconnect() is True


def test_deliberate_disconnect_is_not_undone_by_reconnect(mqtt, clients, ticks):
    mqtt.connect()
    assert mqtt.disconnect() is True
    assert current(clients).published[-1] == (
        topic(dc.T_STATUS), b"offline", True, dc.QOS_STATUS
    )
    assert current(clients).disconnected
    ticks.advance(10 * 60 * 1000)
    assert mqtt.reconnect() is False
    assert mqtt.state == DISCONNECTED


# ---------------------------------------------------------------------
# Publishing and the counters
# ---------------------------------------------------------------------


def test_offline_publish_counts_as_failed(mqtt):
    assert mqtt.publish("data", "{}") is False
    assert mqtt.tele_mqtt()["pub_fail"] == 1


def test_publish_failure_loses_the_connection(mqtt, clients, errors):
    mqtt.connect()
    current(clients).fail_publish = OSError(104)
    assert mqtt.publish("data", "{}") is False
    assert mqtt.state == TRYING_RECONNECT
    assert errors.calls == [("mqtt", "publish", 104, "DEGRADED")]
    assert current(clients).sock.closed


def test_counters_add_up_to_lines_offered(mqtt, clients):
    mqtt.connect()
    for _ in range(3):
        mqtt.publish("data", "{}")
    current(clients).fail_publish = OSError(104)
    mqtt.publish("data", "{}")
    mqtt.publish("data", "{}")  # offline now
    t = mqtt.tele_mqtt()
    assert (t["pub_ok"], t["pub_fail"]) == (3, 2)


def test_status_and_cache_resends_are_not_counted(mqtt, clients):
    mqtt.publish("info", '{"k":"info"}')  # offline: cached, 1 fail
    mqtt.connect()  # online + cached info
    t = mqtt.tele_mqtt()
    assert (t["pub_ok"], t["pub_fail"]) == (0, 1)
    assert len(current(clients).published) == 2


def test_reconnects_count_only_after_the_first(mqtt, clients):
    mqtt.connect()
    assert mqtt.tele_mqtt()["reconnects"] == 0
    current(clients).fail_publish = OSError(104)
    mqtt.publish("data", "{}")
    mqtt.retry()
    mqtt.reconnect()
    assert mqtt.tele_mqtt()["reconnects"] == 1


@pytest.mark.parametrize("failure", [AssertionError(), IndexError(), TypeError()])
def test_umqtt_protocol_errors_count_as_link_errors(mqtt, clients, errors, failure):
    mqtt.connect()
    current(clients).fail_publish = failure
    assert mqtt.publish("data", "{}") is False
    assert mqtt.state == TRYING_RECONNECT
    assert errors.calls == [("mqtt", "publish", -1, "DEGRADED")]


# ---------------------------------------------------------------------
# Retained cache
# ---------------------------------------------------------------------


def test_retained_lines_are_resent_after_reconnect_info_first(mqtt, clients):
    mqtt.connect()
    mqtt.publish("alert", '{"a":1}', alarm_id="temp_high")
    mqtt.publish("info", '{"i":1}')
    current(clients).fail_publish = OSError(104)
    mqtt.publish("data", "{}")
    mqtt.retry()
    mqtt.reconnect()
    sent = [(t, m) for t, m, _, _ in current(clients).published]
    assert sent == [
        (topic(dc.T_STATUS), b"online"),
        (topic(dc.T_INFO), b'{"i":1}'),
        (topic(dc.T_ALERT, alarm_id="temp_high"), b'{"a":1}'),
    ]


def test_state_change_while_offline_is_retained_after_reconnect(mqtt, clients):
    mqtt.connect()
    mqtt.publish("alert", '{"ev":"raised"}', alarm_id="temp_high")
    current(clients).fail_publish = OSError(104)
    mqtt.publish("data", "{}")
    mqtt.publish("alert", '{"ev":"cleared"}', alarm_id="temp_high")  # offline
    mqtt.retry()
    mqtt.reconnect()
    assert current(clients).published[-1][1] == b'{"ev":"cleared"}'


def test_non_retained_kinds_are_not_cached(mqtt, clients):
    mqtt.publish("data", "{}")
    mqtt.publish("tele", "{}")
    mqtt.connect()
    assert len(current(clients).published) == 1  # status only


# ---------------------------------------------------------------------
# Received commands
# ---------------------------------------------------------------------


def test_commands_are_queued_in_order(mqtt, clients):
    mqtt.connect()
    current(clients).inbox = [(topic(dc.T_CMD), b"a"), (dc.T_CMD_ALL.encode(), b"b")]
    mqtt.service()
    assert [mqtt.take_cmd(), mqtt.take_cmd(), mqtt.take_cmd()] == [b"a", b"b", None]


def test_other_topics_are_ignored(mqtt, clients):
    mqtt.connect()
    current(clients).inbox = [(b"thesis/other/cmd", b"x")]
    mqtt.service()
    assert mqtt.take_cmd() is None


def test_queue_is_bounded_in_bytes(mqtt, clients, errors):
    mqtt.connect()
    cmd = topic(dc.T_CMD)
    current(clients).inbox = [(cmd, b"a" * 300), (cmd, b"b" * 300), (cmd, b"c" * 200)]
    mqtt.service()
    assert mqtt.take_cmd() == b"a" * 300
    assert mqtt.take_cmd() == b"c" * 200  # fitted again after b was dropped
    assert mqtt.cmd_dropped == 1
    assert errors.calls == [("mqtt", "cmd_queue_full", 1, "CONNECTED")]


def test_taking_frees_room(mqtt, clients):
    mqtt.connect()
    cmd = topic(dc.T_CMD)
    current(clients).inbox = [(cmd, b"a" * 512)]
    mqtt.service()
    mqtt.take_cmd()
    current(clients).inbox = [(cmd, b"b" * 512)]
    mqtt.service()
    assert mqtt.take_cmd() == b"b" * 512


def test_oversized_command_is_reported(mqtt, clients, errors):
    mqtt.connect()
    current(clients).inbox = [(topic(dc.T_CMD), None)]
    mqtt.service()
    assert mqtt.take_cmd() is None
    assert errors.reasons == ["cmd_too_large"]


def test_receive_is_bounded_per_cycle(mqtt, clients):
    mqtt.connect()
    cmd = topic(dc.T_CMD)
    current(clients).inbox = [(cmd, b"x")] * (config.MQTT_RX_PER_CYCLE + 2)
    mqtt.service()
    assert len(current(clients).inbox) == 2


def test_command_during_publish_is_queued_and_its_error_deferred(mqtt, clients, errors):
    mqtt.connect()
    c = current(clients)
    c.deliver_during_publish = [(topic(dc.T_CMD), None)]
    mqtt.publish("data", "{}")
    assert errors.calls == []  # not from inside the publish
    mqtt.service()
    assert errors.reasons == ["cmd_too_large"]


def test_receive_failure_loses_the_connection(mqtt, clients, errors):
    mqtt.connect()
    current(clients).fail_check = OSError(104)
    mqtt.service()
    assert mqtt.state == TRYING_RECONNECT
    assert errors.reasons == ["recv"]


# ---------------------------------------------------------------------
# Ping and liveness
# ---------------------------------------------------------------------

IDLE_MS = int(config.MQTT_KEEPALIVE * config.MQTT_PING_MARGIN * 1000)


def test_pings_only_when_idle(mqtt, clients, ticks):
    mqtt.connect()
    ticks.advance(IDLE_MS - 1)
    mqtt.service()
    assert current(clients).pings == 0
    ticks.advance(1)
    mqtt.service()
    assert current(clients).pings == 1


def test_publishing_postpones_the_ping(mqtt, clients, ticks):
    mqtt.connect()
    ticks.advance(IDLE_MS - 1)
    mqtt.publish("data", "{}")
    ticks.advance(IDLE_MS - 1)
    mqtt.service()
    assert current(clients).pings == 0


def test_no_answer_to_the_ping_is_a_dead_connection(mqtt, clients, errors, ticks):
    mqtt.connect()
    ticks.advance(IDLE_MS)
    mqtt.service()  # ping
    ticks.advance(config.MQTT_PING_RESPONSE_MS - 1)
    mqtt.service()
    assert mqtt.state == CONNECTED
    ticks.advance(1)
    mqtt.service()
    assert mqtt.state == TRYING_RECONNECT
    assert errors.calls == [("mqtt", "liveness", 110, "DEGRADED")]


def test_an_answer_keeps_the_connection(mqtt, clients, ticks):
    mqtt.connect()
    ticks.advance(IDLE_MS)
    mqtt.service()  # ping
    ticks.advance(50)
    current(clients).last_rx_ms = ticks.ticks_ms()  # PINGRESP arrived
    ticks.advance(config.MQTT_PING_RESPONSE_MS)
    mqtt.service()
    assert mqtt.state == CONNECTED


def test_waiting_pingresp_is_read_before_liveness_is_judged(mqtt, clients, ticks):
    """service() receives first, so a queued answer is never counted as missing."""
    mqtt.connect()
    c = current(clients)
    ticks.advance(IDLE_MS)
    mqtt.service()  # ping
    ticks.advance(config.MQTT_PING_RESPONSE_MS)

    def pingresp_now():
        c.last_rx_ms = ticks.ticks_ms()
        return 0xD0

    c.check_msg = pingresp_now
    mqtt.service()
    assert mqtt.state == CONNECTED


def test_ping_failure_loses_the_connection(mqtt, clients, errors, ticks):
    mqtt.connect()
    current(clients).fail_ping = OSError(104)
    ticks.advance(IDLE_MS)
    mqtt.service()
    assert mqtt.state == TRYING_RECONNECT
    assert errors.reasons == ["ping"]


# ---------------------------------------------------------------------
# on_error
# ---------------------------------------------------------------------


def test_identical_errors_once_per_series(setup, mqtt, errors, ticks):
    arm(setup, fail_connect=OSError(113))
    mqtt.connect()
    for _ in range(3):
        ticks.advance(400_000)
        arm(setup, fail_connect=OSError(113))
        mqtt.reconnect()
    assert errors.reasons == ["connect"]


def test_receiver_may_publish_from_inside_the_report(setup, clients):
    published = []

    def receiver(module, reason, code, state):
        published.append(mqtt.publish("err", json.dumps({"reason": reason})))

    mqtt = MQTT_Handler(
        device_id=DEV, broker="b", on_error=receiver, client_factory=FakeClient
    )
    mqtt.connect()
    current(clients).fail_publish = OSError(104)
    mqtt.publish("data", "{}")
    assert published == [False]  # the err line found the uplink down
    assert mqtt.tele_mqtt()["pub_fail"] == 2


def test_failing_receiver_does_not_break_the_uplink(clients, capsys):
    def broken(*args):
        raise RuntimeError("builder bug")

    mqtt = MQTT_Handler(device_id=DEV, broker="b", on_error=broken,
                        client_factory=FakeClient)
    mqtt.connect()
    current(clients).fail_publish = OSError(104)
    assert mqtt.publish("data", "{}") is False
    assert mqtt.state == TRYING_RECONNECT
    assert "builder bug" in capsys.readouterr().out


def test_default_receiver_prints(clients, capsys):
    mqtt = MQTT_Handler(device_id=DEV, broker="b", client_factory=FakeClient)
    FakeClient.instances = []

    def refuse(**kw):
        c = FakeClient(**kw)
        c.fail_connect = MQTTException(4)
        return c

    mqtt._client_factory = refuse
    mqtt.connect()
    assert "err mqtt connect_refused 4 DEGRADED" in capsys.readouterr().out


# ---------------------------------------------------------------------
# Datenspec
# ---------------------------------------------------------------------


def test_tele_mqtt_validates_in_every_state(setup, mqtt, clients):
    tele = json.loads((EXAMPLES / "tele.jsonl").read_text().splitlines()[0])
    lines = []

    def snapshot():
        lines.append(json.dumps(dict(tele, mqtt=mqtt.tele_mqtt())))

    snapshot()  # DISCONNECTED
    mqtt.connect()
    mqtt.publish("data", "{}")
    snapshot()  # CONNECTED
    current(clients).fail_publish = OSError(104)
    mqtt.publish("data", "{}")
    snapshot()  # TRYING_RECONNECT
    mqtt.retry()
    arm(setup, fail_connect=MQTTException(4))
    mqtt.reconnect()
    snapshot()  # DEGRADED
    for line in lines:
        parse_record(line, forbid_extra=True)


def test_topic_constants_match_the_spec_examples():
    """The topics the handler builds have the shape the spec documents."""
    mqtt = MQTT_Handler(device_id=DEV, client_factory=FakeClient)
    assert mqtt._routes["data"][0] == b"thesis/e6614104032b5a2c/data"
    assert mqtt._routes["ack"][0] == b"thesis/e6614104032b5a2c/cmd/ack"
    assert mqtt._t_cmd_all == b"thesis/all/cmd"
    assert mqtt_helper.MODULE == "mqtt"
