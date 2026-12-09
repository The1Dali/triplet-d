"""The Brain link's real connection (brainlink/mqtt.py) and run command (brainlink/__main__.py).

The paho client is replaced by a fake that records every call, so these tests need neither a broker
nor the paho-mqtt package (one test uses the real package when it is installed). The live run
against the Brain's broker is a manual check.
"""
import asyncio
import logging
import ssl
import threading

import pytest

from twin.brainlink import __main__ as link_main
from twin.brainlink import mqtt
from twin.brainlink.config import load_brainlink_config
from twin.brainlink.mqtt import STATUS_TOPIC, PahoPublisher
from twin.brainlink.runner import ClockNotLive, Message
from twin.brainlink.seal import open_envelope
from twin.settings import ConfigError

KEYS = {"brain": b"brain-test-key", "guardian": b"guardian-test-key"}
PASSWORD = "s3cret-broker-password"
NOW = 1_760_000_000.0


class Ok:
    is_failure = False


class Refused:
    is_failure = True

    def __str__(self):
        return "Not authorized"


class FakeInfo:
    def __init__(self, rc=0, published=True):
        self.rc, self.published = rc, published

    def wait_for_publish(self, timeout=None):
        pass

    def is_published(self):
        return self.published


class FakeClient:
    """Records what the publisher asks of paho; answers like a healthy connection unless told otherwise."""

    def __init__(self, client_id):
        self.client_id = client_id
        self.published, self.rc, self.acked, self.publish_error = [], 0, True, None
        self.disconnected = self.loop_started = self.loop_stopped = False
        self.on_connect = self.on_disconnect = None

    def tls_set(self, **kwargs):
        self.tls = kwargs

    def tls_insecure_set(self, value):
        self.insecure = value

    def username_pw_set(self, username, password=None):
        self.credentials = (username, password)

    def will_set(self, topic, payload, qos=0, retain=False):
        self.will = (topic, payload, qos, retain)

    def reconnect_delay_set(self, min_delay=1, max_delay=120):
        self.delays = (min_delay, max_delay)

    def connect_async(self, host, port=1883, keepalive=60):
        self.target = (host, port, keepalive)

    def loop_start(self):
        self.loop_started = True

    def loop_stop(self):
        self.loop_stopped = True

    def disconnect(self):
        self.disconnected = True

    def publish(self, topic, payload, qos=0, retain=False):
        if self.publish_error is not None:
            raise self.publish_error
        self.published.append((topic, payload, qos, retain))
        return FakeInfo(self.rc, self.acked)


@pytest.fixture
def cfg(tmp_path):
    ca, password = tmp_path / "ca.crt", tmp_path / "twin-password.txt"
    ca.write_text("not a real certificate")
    password.write_text(PASSWORD + "\n")
    base = load_brainlink_config()
    return base.model_copy(update={"broker": base.broker.model_copy(
        update={"ca_file": str(ca), "password_file": str(password)})})


def make(cfg):
    clients = []

    def factory(client_id):
        clients.append(FakeClient(client_id))
        return clients[-1]

    return PahoPublisher(cfg, KEYS, client_factory=factory, clock=lambda: NOW), clients[0]


def connect(publisher, client):
    client.on_connect(client, None, {}, Ok(), None)


def opened(payload, layer="brain"):
    return open_envelope(payload, KEYS[layer], layer)


# ------------------------------------------------------------------ set-up of the client
def test_the_last_will_is_a_sealed_offline_envelope_retained_at_qos_1(cfg):
    _, client = make(cfg)
    topic, payload, qos, retain = client.will
    assert (topic, qos, retain) == (STATUS_TOPIC, 1, True)
    for layer in ("brain", "guardian"):
        body = opened(payload, layer)
        assert body["status"] == "offline" and body["source"] == "twin"
        assert body["id"] and body["timestamp"] == "2025-10-09T08:53:20.000Z"


def test_tls_and_credentials_are_passed_with_verification_on(cfg):
    _, client = make(cfg)
    assert client.client_id == "twin-link"
    assert client.tls["ca_certs"] == cfg.broker.ca_file
    assert client.tls["cert_reqs"] == ssl.CERT_REQUIRED
    assert client.insecure is False                       # the host name is checked too
    assert client.credentials == ("twin", PASSWORD)       # file content, stripped


def test_start_connects_in_the_background_with_the_configured_keepalive(cfg):
    publisher, client = make(cfg)
    publisher.start()
    assert client.target == (cfg.broker.host, cfg.broker.port, cfg.broker.keepalive_s)
    assert client.loop_started


def test_a_missing_ca_or_password_file_stops_with_a_message_that_names_the_file_not_the_secret(cfg, tmp_path):
    no_ca = cfg.model_copy(update={"broker": cfg.broker.model_copy(update={"ca_file": str(tmp_path / "nope.crt")})})
    with pytest.raises(ConfigError, match="CA certificate not found"):
        PahoPublisher(no_ca, KEYS, client_factory=FakeClient)

    no_password = cfg.model_copy(update={"broker": cfg.broker.model_copy(update={"password_file": str(tmp_path / "nope.txt")})})
    with pytest.raises(ConfigError, match="password file not found"):
        PahoPublisher(no_password, KEYS, client_factory=FakeClient)

    empty = tmp_path / "empty.txt"
    empty.write_text("  \n")
    blank = cfg.model_copy(update={"broker": cfg.broker.model_copy(update={"password_file": str(empty)})})
    with pytest.raises(ConfigError, match="empty") as error:
        PahoPublisher(blank, KEYS, client_factory=FakeClient)
    assert PASSWORD not in str(error.value)


# ------------------------------------------------------------------ connecting and reconnecting
def test_reconnect_waits_come_from_the_config_and_every_connect_says_online_again(cfg):
    publisher, client = make(cfg)
    assert client.delays == (cfg.broker.reconnect_min_s, cfg.broker.reconnect_max_s)
    hooks = []
    publisher.on_connected.append(lambda: hooks.append("connected"))

    connect(publisher, client)
    client.on_disconnect(client, None, {}, Refused(), None)
    assert not publisher.connected.is_set()
    connect(publisher, client)                            # paho's thread reconnects: the same callback runs again

    onlines = [p for t, p, q, r in client.published if t == STATUS_TOPIC]
    assert len(onlines) == 2 and publisher.connected.is_set()
    assert all(opened(p)["status"] == "online" for p in onlines)
    assert opened(onlines[0])["id"] != opened(onlines[1])["id"]       # the Brain refuses a repeated id
    assert client.published[0][2:] == (1, True)           # QoS 1, retained
    assert hooks == ["connected", "connected"]


def test_the_twin_going_away_and_coming_back_is_said_on_twin_status(cfg):
    """The link stays connected to the broker while the Twin restarts, so the Last Will never fires:
    the Brain must hear "offline" from the link itself, then "online" again (Brain team live run, 8 Dec)."""
    publisher, client = make(cfg)
    connect(publisher, client)
    publisher.set_twin_status("offline")
    publisher.set_twin_status("offline")                  # said once only
    publisher.set_twin_status("online")
    statuses = [opened(p)["status"] for t, p, q, r in client.published if t == STATUS_TOPIC]
    assert statuses == ["online", "offline", "online"]
    assert all(q == 1 and r for t, p, q, r in client.published if t == STATUS_TOPIC)


def test_a_reconnect_while_the_twin_is_down_says_offline(cfg):
    publisher, client = make(cfg)
    connect(publisher, client)
    publisher.set_twin_status("offline")
    client.on_disconnect(client, None, {}, Refused(), None)
    connect(publisher, client)                            # broker back, Twin still down
    statuses = [opened(p)["status"] for t, p, q, r in client.published if t == STATUS_TOPIC]
    assert statuses == ["online", "offline", "offline"]


def test_a_refused_connection_is_logged_without_the_password_and_does_not_count_as_connected(cfg, caplog):
    publisher, client = make(cfg)
    with caplog.at_level(logging.DEBUG):
        client.on_connect(client, None, {}, Refused(), None)
    assert not publisher.connected.is_set() and not client.published
    assert "Not authorized" in caplog.text
    assert PASSWORD not in caplog.text and "brain-test-key" not in caplog.text


def test_a_failing_connect_hook_does_not_stop_the_connection(cfg):
    publisher, client = make(cfg)
    publisher.on_connected.append(lambda: 1 / 0)
    connect(publisher, client)
    assert publisher.connected.is_set()


# ------------------------------------------------------------------ publishing
async def test_publish_hands_the_message_to_paho_unchanged(cfg):
    publisher, client = make(cfg)
    connect(publisher, client)
    await publisher.publish(Message("city/port/sensor/water_level/wat-02", "payload", 0, False))
    await publisher.publish(Message("twin/meta", "city", 1, True))
    assert client.published[-2:] == [("city/port/sensor/water_level/wat-02", "payload", 0, False),
                                     ("twin/meta", "city", 1, True)]


async def test_publishing_while_disconnected_raises_instead_of_queueing(cfg):
    publisher, client = make(cfg)
    with pytest.raises(ConnectionError):
        await publisher.publish(Message("t", "p", 0, False))
    assert not client.published


async def test_a_publish_that_fails_inside_paho_surfaces_as_an_exception(cfg):
    publisher, client = make(cfg)
    connect(publisher, client)
    client.rc = 4                                         # paho's "no connection" answer
    with pytest.raises(ConnectionError):
        await publisher.publish(Message("t", "p", 0, False))
    client.rc, client.publish_error = 0, ValueError("payload too large")
    with pytest.raises(ValueError):
        await publisher.publish(Message("t", "p", 0, False))


async def test_a_qos_1_message_the_broker_never_acknowledges_raises(cfg):
    publisher, client = make(cfg)
    connect(publisher, client)
    client.acked = False
    with pytest.raises(TimeoutError):
        await publisher.publish(Message("twin/meta", "city", 1, True))


# ------------------------------------------------------------------ leaving
async def test_stop_says_offline_before_disconnecting(cfg):
    publisher, client = make(cfg)
    connect(publisher, client)
    await publisher.stop()
    topic, payload, qos, retain = client.published[-1]
    assert (topic, qos, retain) == (STATUS_TOPIC, 1, True) and opened(payload)["status"] == "offline"
    assert client.disconnected and client.loop_stopped


async def test_stop_while_disconnected_still_leaves_cleanly(cfg):
    publisher, client = make(cfg)
    await publisher.stop()
    assert not client.published and client.disconnected and client.loop_stopped


# ------------------------------------------------------------------ the real library, when installed
def test_the_real_paho_client_is_built_the_way_the_brain_builds_its_own():
    paho = pytest.importorskip("paho.mqtt.client")
    client = mqtt._paho_client("twin-link")
    assert isinstance(client, paho.Client)
    assert client._protocol == paho.MQTTv311


# ------------------------------------------------------------------ the run command
class FakeTwin:
    def __init__(self, fingerprint="fp-1"):
        self.fingerprint = fingerprint

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def health(self):
        return {"city_fingerprint": self.fingerprint}

    async def readings(self):
        raise ClockNotLive("Start the Twin with TWIN_CLOCK_START=now")


class FakeLinkPublisher:
    def __init__(self, cfg, keys):
        self.connected, self.on_connected = threading.Event(), []
        self.started = self.stopped = False

    def start(self):
        self.started = True

    async def stop(self):
        self.stopped = True

    async def publish(self, message):
        pass


async def test_a_city_that_differs_from_the_twins_is_refused_before_anything_connects(cfg):
    made = []

    def publisher_factory(c, k):
        made.append(FakeLinkPublisher(c, k))
        return made[0]

    with pytest.raises(ConfigError, match="fingerprint"):
        await link_main.run(cfg, KEYS, "city-brain-key", {}, "fp-ours",
                            publisher_factory=publisher_factory, reader_factory=lambda url, key: FakeTwin("fp-theirs"))
    assert made == []


async def test_a_twin_that_cannot_be_reached_gives_a_plain_message(cfg):
    class Down(FakeTwin):
        async def __aenter__(self):
            raise OSError("connection refused")

    with pytest.raises(ConfigError, match="Cannot read the Twin"):
        await link_main.run(cfg, KEYS, "city-brain-key", {}, "fp-1", reader_factory=lambda url, key: Down())


async def test_the_link_leaves_cleanly_when_the_runner_stops_it(cfg):
    made = []

    def publisher_factory(c, k):
        made.append(FakeLinkPublisher(c, k))
        return made[0]

    with pytest.raises(ClockNotLive):
        await link_main.run(cfg, KEYS, "city-brain-key", {}, "fp-1",
                            publisher_factory=publisher_factory, reader_factory=lambda url, key: FakeTwin("fp-1"))
    assert made[0].started and made[0].stopped          # offline is sent on the way out
    assert len(made[0].on_connected) == 1               # the "send the city again" hook is wired


async def test_the_status_line_is_printed_on_schedule(cfg):
    lines = []

    class Slow(FakeTwin):
        async def readings(self):
            await asyncio.sleep(0.05)
            raise ClockNotLive("stop")

    with pytest.raises(ClockNotLive):
        await link_main.run(cfg, KEYS, "city-brain-key", {}, "fp-1", publisher_factory=FakeLinkPublisher,
                            reader_factory=lambda url, key: Slow("fp-1"), status_every=0.01, printer=lines.append)
    assert lines and all(line.startswith("Brain link: DOWN") for line in lines)


def test_the_status_line_shows_counters_and_ranges_and_nothing_secret():
    stats = {"sent": 120, "skipped": {"unknown_sensor": 2, "not_finite": 0}, "stale_blocked": 0, "late_sent": 3,
             "publish_errors": 1, "last_tick": 14,
             "observed_range": {"water_level": {"min": 0.2, "max": 0.9}}}
    line = link_main.status_line(stats, True)
    assert line.startswith("Brain link: connected | sent 120")
    assert "| stale blocked 0 | late sent 3 |" in line
    assert "'unknown_sensor': 2" in line and "not_finite" not in line     # zero counts are left out
    assert "'water_level': {'min': 0.2, 'max': 0.9}" in line
    assert "DOWN" in link_main.status_line(stats, False)


def test_the_city_brain_key_is_read_from_the_environment_and_a_missing_one_names_only_the_variable(monkeypatch, tmp_path):
    monkeypatch.setattr(link_main, "TWIN_ROOT", tmp_path)
    monkeypatch.setitem(link_main.LinkSecret.model_config, "env_file", tmp_path / "no.env")
    monkeypatch.setenv("TWIN_KEY_CITY_BRAIN", "a-long-enough-key")
    assert link_main.load_link_secret() == "a-long-enough-key"
    monkeypatch.setenv("TWIN_KEY_CITY_BRAIN", "short")
    with pytest.raises(ConfigError, match="TWIN_KEY_CITY_BRAIN") as error:
        link_main.load_link_secret()
    assert "short" not in str(error.value)
