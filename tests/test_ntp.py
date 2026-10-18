import errno
import json
import struct

import config
import pytest
import records
from datenspec.models import TeleNtp, parse_record
from net.ntp import NtpClient

NTP_TO_UNIX_S = 2208988800
# MicroPython's own errno values (MICROPY_USE_INTERNAL_ERRNO), not the host's:
# CPython on macOS has EAGAIN = 35.
MP_EAGAIN = 11
# 2026-10-18 12:00:00 UTC, in Unix ms.
NOON = 1792324800 * 1000


def ntp_stamp(unix_ms: int) -> bytes:
    """A 64 bit NTP timestamp, wrapped into the 2036 era like a real server."""
    seconds, ms = divmod(unix_ms, 1000)
    ntp_s = (seconds + NTP_TO_UNIX_S) & 0xFFFFFFFF
    # Rounded up, so that the client's floor reads back exactly ms.
    return struct.pack("!II", ntp_s, -(-(ms << 32) // 1000))


class Clock:
    def __init__(self):
        self.now = 0

    def __call__(self) -> int:
        return self.now


class FakeUdp:
    """One UDP socket with MicroPython's non-blocking recv semantics."""

    def __init__(self, net):
        self.net = net
        self.rx: list[bytes] = []
        self.sent: list[tuple] = []
        self.blocking = True
        self.closed = False

    def setblocking(self, flag: bool) -> None:
        self.blocking = flag

    def sendto(self, data, addr) -> None:
        if self.net.send_error is not None:
            raise OSError(self.net.send_error)
        self.sent.append((bytes(data), addr))

    def recv(self, n: int) -> bytes:
        assert not self.blocking, "would block the sampling loop"
        if not self.rx:
            raise OSError(MP_EAGAIN)
        return self.rx.pop(0)[:n]

    def close(self) -> None:
        self.closed = True


class FakeNet:
    """The socket module as net.ntp uses it, with a scriptable server."""

    AF_INET = 2
    SOCK_DGRAM = 2

    def __init__(self):
        self.sockets: list[FakeUdp] = []
        self.resolved: list[str] = []
        self.resolve_error: int | None = None
        self.send_error: int | None = None

    def getaddrinfo(self, host, port):
        if self.resolve_error is not None:
            raise OSError(self.resolve_error)
        self.resolved.append(host)
        return [(2, 2, 0, "", (host, port))]

    def socket(self, family, kind):
        sock = FakeUdp(self)
        self.sockets.append(sock)
        return sock

    @property
    def last(self) -> FakeUdp:
        return self.sockets[-1]

    def reply(
        self,
        t2: int,
        t3: int | None = None,
        flags: int = 0x24,
        stratum: int = 2,
        origin: bytes | None = None,
    ) -> None:
        """Queues the server's answer to the last request."""
        request = self.last.sent[-1][0]
        packet = bytearray(48)
        packet[0] = flags
        packet[1] = stratum
        packet[24:32] = request[40:48] if origin is None else origin
        packet[32:40] = ntp_stamp(t2)
        packet[40:48] = ntp_stamp(t2 if t3 is None else t3)
        self.last.rx.append(bytes(packet))


class ErrorLog:
    def __init__(self):
        self.calls: list[tuple] = []

    def __call__(self, module, reason, code, state):
        self.calls.append((module, reason, code, state))

    @property
    def reasons(self) -> list[str]:
        return [c[1] for c in self.calls]


@pytest.fixture
def setup():
    clock, net, errors = Clock(), FakeNet(), ErrorLog()
    client = NtpClient("10.0.0.1", now_ms=clock, sock_mod=net, on_error=errors)
    return clock, net, errors, client


def sync(clock, net, client, unix_ms: int, rtt: int = 40) -> None:
    """One complete exchange: request at clock.now, reply after rtt ms."""
    client.service()
    clock.now += rtt
    net.reply(unix_ms)
    client.service()


# ---------------------------------------------------------------------
# Before the first sync
# ---------------------------------------------------------------------


def test_unsynced_gives_null_ts_and_null_tele(setup):
    _, _, _, client = setup
    assert not client.synced
    assert client.unix_s(12345) is None
    assert client.tele() is None


def test_first_service_sends_a_client_request(setup):
    _, net, _, client = setup
    client.service()
    [(packet, addr)] = net.last.sent
    assert addr == ("10.0.0.1", 123)
    assert len(packet) == 48
    assert packet[0] == 0x23  # leap 0, version 4, mode 3
    assert packet[40:48] != bytes(8)  # nonce for the originate check
    assert not net.last.blocking


# ---------------------------------------------------------------------
# A sync and what it gives ts
# ---------------------------------------------------------------------


def test_sync_maps_up_to_unix_at_the_midpoint(setup):
    clock, net, _, client = setup
    clock.now = 10_000
    # Server time NOON belongs to the midpoint of the 40 ms exchange.
    sync(clock, net, client, NOON, rtt=40)
    assert client.synced
    assert client.unix_s(10_020) == NOON // 1000
    assert client.unix_s(10_020 + 3_600_000) == NOON // 1000 + 3600
    assert net.last.closed


def test_ts_floors_like_time_time(setup):
    clock, net, _, client = setup
    sync(clock, net, client, NOON + 999, rtt=0)
    assert client.unix_s(0) == NOON // 1000
    assert client.unix_s(1) == NOON // 1000 + 1


def test_server_processing_time_is_split_like_the_round_trip(setup):
    clock, net, _, client = setup
    client.service()
    clock.now += 100
    net.reply(NOON, NOON + 60)  # received at NOON, sent 60 ms later
    client.service()
    # Device midpoint 50 ms belongs to server midpoint NOON + 30 ms.
    assert client.unix_s(50 - 30) == NOON // 1000
    assert client.unix_s(50 - 31) == NOON // 1000 - 1


def test_first_sync_reports_no_correction(setup):
    clock, net, _, client = setup
    clock.now = 5_000
    sync(clock, net, client, NOON, rtt=40)
    assert client.tele() == {"last_up": 5.02, "last_corr": 0.0}


def test_resync_reports_the_drift_as_last_corr(setup):
    clock, net, _, client = setup
    sync(clock, net, client, NOON, rtt=0)
    clock.now += config.NTP_RESYNC_S * 1000
    # The Pico's clock ran 250 ms slow against the server over the hour.
    sync(clock, net, client, NOON + config.NTP_RESYNC_S * 1000 + 250, rtt=0)
    tele = client.tele()
    assert tele["last_corr"] == pytest.approx(0.25)
    assert tele["last_up"] == pytest.approx(config.NTP_RESYNC_S)


def test_no_new_request_before_the_resync_is_due(setup):
    clock, net, _, client = setup
    sync(clock, net, client, NOON)
    clock.now += config.NTP_RESYNC_S * 1000 - 100
    client.service()
    assert len(net.sockets) == 1
    clock.now += 100
    client.service()
    assert len(net.sockets) == 2


def test_timestamps_after_the_2036_wrap(setup):
    clock, net, _, client = setup
    after_wrap = (2**32 - NTP_TO_UNIX_S + 86_400) * 1000  # a day into era 1
    sync(clock, net, client, after_wrap, rtt=0)
    assert client.unix_s(0) == after_wrap // 1000


def test_ts_and_tele_ntp_pass_the_datenspec(setup):
    clock, net, _, client = setup
    sync(clock, net, client, NOON)
    builder = records.RecordBuilder(
        "e6614104032b5a2c", "1.0.0+f33c1c4", 3, now_ms=clock, unix_s=client.unix_s
    )
    clock.now += 1234
    record = builder.build("log", {"lvl": "info", "module": "ntp", "msg": "synced"})
    assert record["ts"] == NOON // 1000 + 1
    parse_record(json.dumps(record), forbid_extra=True)
    TeleNtp.model_validate(client.tele())


# ---------------------------------------------------------------------
# Never blocking
# ---------------------------------------------------------------------


def test_waiting_for_the_reply_is_not_an_error(setup):
    clock, net, errors, client = setup
    client.service()
    clock.now += config.NTP_TIMEOUT_MS
    client.service()
    assert errors.calls == []
    assert not net.last.closed


def test_no_reply_times_out_and_retries(setup):
    clock, net, errors, client = setup
    client.service()
    clock.now += config.NTP_TIMEOUT_MS + 1
    client.service()
    assert errors.reasons == ["no reply"]
    assert net.last.closed
    clock.now += config.NTP_RETRY_S * 1000 - 1
    client.service()
    assert len(net.sockets) == 1
    clock.now += 1
    client.service()
    assert len(net.sockets) == 2


def test_a_reply_read_too_late_is_discarded(setup):
    clock, net, errors, client = setup
    client.service()
    clock.now += config.NTP_MAX_RTT_MS + 1
    net.reply(NOON)
    client.service()
    assert errors.reasons == ["reply too late"]
    assert not client.synced


# ---------------------------------------------------------------------
# Replies that cannot be used
# ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs, reason",
    [
        ({"flags": 0xE4}, "server not synchronised"),  # leap indicator 3
        ({"flags": 0x23}, "reply not from a server"),  # mode 3
        ({"stratum": 0}, "server refused"),  # kiss-o'-death
        ({"stratum": 16}, "server refused"),
        ({"origin": bytes(8)}, "reply to another request"),
    ],
)
def test_unusable_replies_are_rejected(setup, kwargs, reason):
    clock, net, errors, client = setup
    client.service()
    clock.now += 10
    net.reply(NOON, **kwargs)
    client.service()
    assert errors.reasons == [reason]
    assert not client.synced


def test_short_reply_is_rejected(setup):
    clock, net, errors, client = setup
    client.service()
    net.last.rx.append(b"\x24\x02")
    client.service()
    assert errors.reasons == ["reply too short"]


# ---------------------------------------------------------------------
# Network failures and error reporting
# ---------------------------------------------------------------------


def test_send_failure_reports_errno_and_retries(setup):
    clock, net, errors, client = setup
    net.send_error = errno.EHOSTUNREACH
    client.service()
    assert errors.calls == [("ntp", "send failed", errno.EHOSTUNREACH, None)]
    assert net.last.closed
    net.send_error = None
    clock.now += config.NTP_RETRY_S * 1000
    sync(clock, net, client, NOON)
    assert client.synced


def test_resolve_failure_is_reported(setup):
    _, net, errors, client = setup
    net.resolve_error = -2
    client.service()
    assert errors.reasons == ["resolve failed"]
    assert net.sockets == []


def test_the_address_is_resolved_once(setup):
    clock, net, _, client = setup
    sync(clock, net, client, NOON)
    clock.now += config.NTP_RESYNC_S * 1000
    sync(clock, net, client, NOON + config.NTP_RESYNC_S * 1000)
    assert net.resolved == ["10.0.0.1"]


def test_repeated_errors_are_reported_once_until_a_sync(setup):
    clock, net, errors, client = setup
    for _ in range(3):
        client.service()
        clock.now += config.NTP_TIMEOUT_MS + 1
        client.service()
        clock.now += config.NTP_RETRY_S * 1000
    assert errors.reasons == ["no reply"]
    sync(clock, net, client, NOON)
    clock.now += config.NTP_RESYNC_S * 1000
    client.service()
    clock.now += config.NTP_TIMEOUT_MS + 1
    client.service()
    assert errors.reasons == ["no reply", "no reply"]


def test_set_server_asks_the_new_one_right_away_and_keeps_the_mapping(setup):
    clock, net, _, client = setup
    sync(clock, net, client, NOON)
    client.service()  # nothing due
    client.set_server("10.0.0.2")
    client.service()
    assert net.last.sent[-1][1] == ("10.0.0.2", 123)
    assert client.unix_s(0) is not None
