"""Link: keeping the station joined in non-blocking steps."""

import network
import pytest
from net import wifi
from net.wifi import JOINING, LOST, UP, WAITING, Link

HOME = {"ssid": "home", "password": "pw"}
HOTSPOT = {"ssid": "hotspot", "password": "pw", "broker": None}


class FakeWlan:
    """
    The station interface as Link uses it.

    A join started with connect() turns into GOT_IP after join_ms if the
    SSID is in reachable, else into answer, which defaults to NO_AP_FOUND.
    """

    def __init__(self, ticks, connected=False):
        self.ticks = ticks
        self.connected = connected
        self.reachable: set = set()
        self.answer = network.STAT_NO_AP_FOUND
        self.join_ms = 2_000
        self.joins: list = []
        self._ssid = None
        self._started = 0

    def isconnected(self):
        return self.connected

    def connect(self, ssid, password=None):
        self.joins.append(ssid)
        self._ssid = ssid
        self._started = self.ticks.now
        self.connected = False

    def disconnect(self):
        self.connected = False

    def status(self, *args):
        if self._ssid is None:
            return network.STAT_IDLE
        if self._ssid in self.reachable:
            if self.ticks.now - self._started >= self.join_ms:
                self.connected = True
                return network.STAT_GOT_IP
            return network.STAT_CONNECTING
        return self.answer


class Sink:
    def __init__(self):
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)


@pytest.fixture
def wlan(ticks):
    return FakeWlan(ticks)


@pytest.fixture
def joins():
    return []


@pytest.fixture
def errors():
    return Sink()


def make_link(wlan, net=None, networks=(HOME, HOTSPOT), joins=None, errors=None):
    def on_join(w, n):
        if joins is not None:
            joins.append(n["ssid"])

    return Link(wlan, net, list(networks), on_join=on_join, on_error=errors)


def run(link, ticks, ms, step=100):
    """Calls service() every step ms for ms, like the loop would."""
    for _ in range(ms // step):
        ticks.advance(step)
        link.service()


def test_joined_at_boot_starts_up(wlan, joins):
    wlan.connected = True
    link = make_link(wlan, HOME, joins=joins)
    assert link.state == UP
    assert link.up()
    link.service()
    assert wlan.joins == []
    assert joins == []  # the boot's join is not handed to on_join


def test_failed_boot_retries_after_the_delay(wlan, ticks, joins):
    link = make_link(wlan, joins=joins)
    assert link.state == WAITING
    wlan.reachable = {"home"}
    run(link, ticks, 9_900)
    assert wlan.joins == []
    run(link, ticks, 200)
    assert wlan.joins == ["home"]
    assert link.state == JOINING
    run(link, ticks, 2_000)
    assert link.state == UP
    assert joins == ["home"]


def test_service_never_blocks(wlan, ticks):
    link = make_link(wlan)
    wlan.reachable = {"home"}
    ticks.advance(10_000)
    before = ticks.now
    link.service()
    assert ticks.now == before  # no sleep inside a step
    assert link.state == JOINING


def test_lost_link_gets_a_grace_for_the_driver(wlan, ticks):
    wlan.connected = True
    link = make_link(wlan, HOME)
    wlan.connected = False
    link.service()
    assert link.state == LOST
    run(link, ticks, 5_000)
    wlan.connected = True  # the driver rejoined by itself
    link.service()
    assert link.state == UP
    assert wlan.joins == []


def test_lost_link_rejoins_the_last_network_first(wlan, ticks, joins):
    wlan.connected = True
    link = make_link(wlan, HOTSPOT, joins=joins)
    wlan.connected = False
    wlan.reachable = {"hotspot", "home"}
    run(link, ticks, 10_100)
    assert wlan.joins == ["hotspot"]
    run(link, ticks, 2_000)
    assert joins == ["hotspot"]


def test_a_failing_network_moves_on_to_the_next(wlan, ticks, joins):
    link = make_link(wlan, joins=joins)
    wlan.reachable = {"hotspot"}
    run(link, ticks, 10_100)
    assert wlan.joins == ["home", "hotspot"]  # home answered NO_AP_FOUND
    run(link, ticks, 2_000)
    assert link.state == UP
    assert joins == ["hotspot"]


def test_a_silent_network_times_out(wlan, ticks, monkeypatch):
    monkeypatch.setattr(wifi.config, "WIFI_CONNECT_TIMEOUT", 5)
    wlan.answer = network.STAT_CONNECTING  # never answers
    link = make_link(wlan)
    run(link, ticks, 10_100)
    assert wlan.joins == ["home"]
    run(link, ticks, 4_800)
    assert wlan.joins == ["home"]
    run(link, ticks, 300)
    assert wlan.joins == ["home", "hotspot"]


def test_rounds_back_off_and_report_once(wlan, ticks, errors):
    link = make_link(wlan, errors=errors)
    # Round 1 at 10 s: each failure is read on the step after its join.
    run(link, ticks, 10_200)
    assert link.state == WAITING
    assert len(errors.calls) == 1
    module, reason, code, state = errors.calls[0]
    assert module == "wifi"
    assert "home: status -2" in reason
    assert code == network.STAT_NO_AP_FOUND
    assert state is None

    n = len(wlan.joins)
    run(link, ticks, 19_900)
    assert len(wlan.joins) == n  # the next round 20 s after this one ended
    run(link, ticks, 200)
    assert len(wlan.joins) == n + 2
    assert len(errors.calls) == 1  # one err per outage


def test_backoff_is_capped(wlan, ticks):
    link = make_link(wlan)
    run(link, ticks, 2_000_000, step=1_000)
    n = len(wlan.joins)
    run(link, ticks, 300_000, step=1_000)
    assert len(wlan.joins) == n + 2


def test_a_join_resets_backoff_and_reporting(wlan, ticks, errors):
    link = make_link(wlan, errors=errors)
    run(link, ticks, 100_000, step=1_000)
    wlan.reachable = {"home"}
    run(link, ticks, 400_000, step=1_000)
    assert link.state == UP
    wlan.reachable = set()
    wlan.connected = False
    link.service()
    run(link, ticks, 10_200)  # grace, then one failed round
    assert len(errors.calls) == 2
    n = len(wlan.joins)
    run(link, ticks, 10_100)  # the shortest delay again
    assert len(wlan.joins) == n + 2


def test_without_networks_nothing_is_tried(wlan, ticks):
    link = make_link(wlan, networks=())
    run(link, ticks, 100_000, step=1_000)
    assert wlan.joins == []
    assert not link.up()


# ---------------------------------------------------------------------
# The boot scan
# ---------------------------------------------------------------------


class ScanningWlan:
    """Only what _candidates asks of the interface: a scan result."""

    def __init__(self, results):
        self._results = results

    def scan(self):
        return self._results


def test_candidates_orders_visible_networks_by_signal():
    wlan = ScanningWlan(
        [
            (b"hotspot", b"", 1, -70, 0, False),
            (b"home", b"", 6, -40, 0, False),
            (b"home", b"", 11, -60, 0, False),
        ]
    )
    assert wifi._candidates(wlan, [HOME, HOTSPOT]) == [HOME, HOTSPOT]
    assert wifi._candidates(wlan, [HOTSPOT, HOME]) == [HOME, HOTSPOT]


def test_candidates_skips_a_neighbour_whose_ssid_is_not_utf8():
    # A Latin-1 name from a router next door; it must not end the boot.
    wlan = ScanningWlan(
        [
            (b"Caf\xe9", b"", 1, -30, 0, False),
            (b"home", b"", 6, -50, 0, False),
        ]
    )
    assert wifi._candidates(wlan, [HOTSPOT, HOME]) == [HOME, HOTSPOT]
