"""The Brain link's run command (brainlink/__main__.py), driven by fake Twin sessions.

These tests show what happens when the Twin goes away: the link keeps its publisher, runner and
counters, opens a fresh session, and carries on. No network, no broker, no real Twin.
"""
import asyncio
import logging
import time
from datetime import datetime, timezone

import pytest

from twin.brainlink import __main__ as link_main
from twin.brainlink.config import load_brainlink_config
from twin.brainlink.runner import ClockNotLive
from twin.brainlink.seal import open_envelope
from twin.settings import ConfigError

CFG = load_brainlink_config()
KEYS = {"brain": b"brain-test-key", "guardian": b"guardian-test-key"}
ZONES = {"WAT-02": "port", "WAT-03": "port"}
RUN_IDS = {"run-a", "run-b"}


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class FakePublisher:
    def __init__(self, cfg, keys):
        self.connected = asyncio.Event()
        self.connected.set()
        self.on_connected = []
        self.published = []
        self.stopped = False

    def start(self):
        pass

    async def stop(self):
        self.stopped = True

    async def publish(self, message):
        self.published.append(message)


class FakeSession:
    """One fake Twin connection. `plan` says what each readings() call does."""

    def __init__(self, run_id, plan, opened, *, fingerprint="fp", health_error=None, health_step=None,
                 when=time.time, blocked=None):
        self.run_id = run_id
        self.plan = list(plan)
        self.opened = opened
        self.fingerprint = fingerprint
        self.health_error = health_error
        self.health_step = health_step
        self.when = when
        self.blocked = blocked
        self.calls = 0
        self.tick = 0

    async def __aenter__(self):
        self.opened.append("open")
        return self

    async def __aexit__(self, *exc):
        self.opened.append("close")

    async def health(self):
        if self.health_error is not None:
            raise self.health_error
        if self.health_step == "cancel_self":
            asyncio.current_task().cancel()
            await asyncio.sleep(0)
        return {"city_fingerprint": self.fingerprint}

    async def readings(self):
        step = self.plan[min(self.calls, len(self.plan) - 1)]
        self.calls += 1
        if step == "ok":
            self.tick += 1
            return {
                "run_id": self.run_id,
                "tick": self.tick,
                "tick_seconds": 1.0,
                "readings": [{
                    "run_id": self.run_id,
                    "reading_id": f"{self.run_id}-{self.tick}",
                    "tick": self.tick,
                    "timestamp": iso(self.when()),
                    "node_id": "WAT-02",
                    "device_id": "WAT-02.water_level",
                    "sensor": "water_level",
                    "channel": None,
                    "value": 180.0,
                    "unit": "cm",
                }],
            }
        if step == "die":
            raise ConnectionError("All connection attempts failed")
        if step == "group_die":
            raise ExceptionGroup("g", [ConnectionError("All connection attempts failed")])
        if step == "group_clock":
            raise ExceptionGroup("g", [ClockNotLive("TWIN_CLOCK_START=now")])
        if step == "group_config":
            raise ExceptionGroup("g", [ConfigError("bad config")])
        if step == "cancel_self":
            asyncio.current_task().cancel()
            await asyncio.sleep(0)
        if step == "block":
            if self.blocked is not None:
                self.blocked.set()
            await asyncio.sleep(3600)
        raise AssertionError(f"unknown plan step {step!r}")


def make_sessions(sessions):
    queue = list(sessions)
    made = []

    def reader_factory(url, key):
        session = queue.pop(0)
        made.append(session)
        return session

    return reader_factory, made


def make_publishers():
    made = []

    def publisher_factory(cfg, keys):
        publisher = FakePublisher(cfg, keys)
        made.append(publisher)
        return publisher

    return publisher_factory, made


async def wait_until(predicate, timeout=2.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("timed out waiting for the link")
        await asyncio.sleep(0.005)


def published_run_ids(publishers):
    found = set()
    for publisher in publishers:
        for message in publisher.published:
            if not message.topic.startswith("city/"):
                continue
            body = open_envelope(message.payload, KEYS["brain"], "brain")
            correlation_id = str(body.get("correlation_id") or "")
            for run_id in RUN_IDS:
                if correlation_id.startswith(run_id):
                    found.add(run_id)
    return found


async def test_link_survives_twin_going_away():
    opened = []
    sessions = [
        FakeSession("run-a", ["ok", "ok", "die"], opened),
        FakeSession("run-b", ["ok", "ok", "block"], opened),
    ]
    reader_factory, made = make_sessions(sessions)
    publisher_factory, publishers = make_publishers()

    task = asyncio.create_task(link_main.run(
        CFG, KEYS, "city-brain-key", ZONES, "fp",
        publisher_factory=publisher_factory, reader_factory=reader_factory,
        status_every=999, poll_seconds=0.001, retry_wait_min=0.001, retry_wait_max=0.002))

    await wait_until(lambda: published_run_ids(publishers) >= RUN_IDS)

    assert len(made) >= 2
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert opened.count("open") == opened.count("close")
    assert publishers[0].stopped


async def test_link_survives_session_cancelled_from_inside():
    opened = []
    sessions = [
        FakeSession("run-a", ["ok", "cancel_self"], opened),
        FakeSession("run-b", ["ok", "ok", "block"], opened),
    ]
    reader_factory, made = make_sessions(sessions)
    publisher_factory, publishers = make_publishers()

    task = asyncio.create_task(link_main.run(
        CFG, KEYS, "city-brain-key", ZONES, "fp",
        publisher_factory=publisher_factory, reader_factory=reader_factory,
        status_every=999, poll_seconds=0.001, retry_wait_min=0.001, retry_wait_max=0.002))

    await wait_until(lambda: published_run_ids(publishers) >= RUN_IDS)

    assert len(made) >= 2
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert opened.count("open") == opened.count("close")
    assert publishers[0].stopped


async def test_first_session_failure_exits_with_config_error():
    opened = []
    failing = FakeSession("run-a", [], opened, health_error=OSError("connection refused"))
    publisher_factory, publishers = make_publishers()

    with pytest.raises(ConfigError, match="Cannot read the Twin") as error:
        await link_main.run(
            CFG, KEYS, "city-brain-key", ZONES, "fp",
            publisher_factory=publisher_factory,
            reader_factory=lambda url, key: failing,
            status_every=999, poll_seconds=0.001, retry_wait_min=0.001, retry_wait_max=0.002)

    assert "connection refused" not in str(error.value)      # the type is named, not the raw text
    assert publishers == []
    assert opened == ["open", "close"]


async def test_fingerprint_change_after_restart_exits():
    opened = []
    sessions = [
        FakeSession("run-a", ["ok", "die"], opened),
        FakeSession("run-b", ["ok"], opened, fingerprint="fp-other"),
    ]
    reader_factory, made = make_sessions(sessions)
    publisher_factory, publishers = make_publishers()

    with pytest.raises(ConfigError, match="fingerprint"):
        await asyncio.wait_for(link_main.run(
            CFG, KEYS, "city-brain-key", ZONES, "fp",
            publisher_factory=publisher_factory, reader_factory=reader_factory,
            status_every=999, poll_seconds=0.001, retry_wait_min=0.001, retry_wait_max=0.002), timeout=2)

    assert len(made) == 2
    assert opened.count("open") == opened.count("close")
    assert publishers[0].stopped


async def test_clock_not_live_still_stops_the_link():
    opened = []
    stale = FakeSession("run-a", ["ok"], opened, when=lambda: time.time() - 60)
    publisher_factory, publishers = make_publishers()

    with pytest.raises(ClockNotLive, match="TWIN_CLOCK_START=now"):
        await asyncio.wait_for(link_main.run(
            CFG, KEYS, "city-brain-key", ZONES, "fp",
            publisher_factory=publisher_factory,
            reader_factory=lambda url, key: stale,
            status_every=999, poll_seconds=0.001, retry_wait_min=0.001, retry_wait_max=0.002), timeout=2)

    assert opened == ["open", "close"]
    assert publishers[0].stopped


async def test_retry_wait_grows_and_resets(monkeypatch):
    opened = []
    blocked = asyncio.Event()
    sessions = [
        FakeSession("run-1", ["die"], opened),
        FakeSession("run-2", ["die"], opened),
        FakeSession("run-3", ["die"], opened),
        FakeSession("run-4", ["die"], opened),
        FakeSession("run-5", ["ok", "die"], opened),
        FakeSession("run-6", ["block"], opened, blocked=blocked),
    ]
    reader_factory, made = make_sessions(sessions)
    publisher_factory, publishers = make_publishers()

    waits = []
    real_sleep = asyncio.sleep

    async def fake_sleep(seconds):
        if 0.005 <= seconds <= 1.0:                          # the retry waits, not polls or status lines
            waits.append(seconds)
            return
        await real_sleep(seconds)

    monkeypatch.setattr(link_main.asyncio, "sleep", fake_sleep)

    task = asyncio.create_task(link_main.run(
        CFG, KEYS, "city-brain-key", ZONES, "fp",
        publisher_factory=publisher_factory, reader_factory=reader_factory,
        status_every=999, poll_seconds=0.001, retry_wait_min=0.01, retry_wait_max=0.04))

    try:
        await asyncio.wait_for(blocked.wait(), timeout=2)
        assert waits == [0.01, 0.02, 0.04, 0.04, 0.01]
        assert not task.done()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert len(made) == 6
    assert opened.count("open") == opened.count("close")
    assert publishers[0].stopped


async def test_a_session_that_fails_with_an_exception_group_keeps_the_link_and_logs_the_cause(caplog):
    opened = []
    sessions = [
        FakeSession("run-a", ["group_die"], opened),
        FakeSession("run-b", ["ok", "block"], opened),
    ]
    reader_factory, made = make_sessions(sessions)
    publisher_factory, publishers = make_publishers()
    caplog.set_level(logging.WARNING, logger="twin.brainlink")

    task = asyncio.create_task(link_main.run(
        CFG, KEYS, "city-brain-key", ZONES, "fp",
        publisher_factory=publisher_factory, reader_factory=reader_factory,
        status_every=999, poll_seconds=0.001, retry_wait_min=0.001, retry_wait_max=0.002))

    try:
        await wait_until(lambda: "run-b" in published_run_ids(publishers))
        assert len(made) >= 2
        assert not task.done()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert "ConnectionError" in caplog.text
    assert "ExceptionGroup" not in caplog.text
    assert opened.count("open") == opened.count("close")
    assert publishers[0].stopped


async def test_an_exception_group_with_clock_not_live_stops_the_link():
    opened = []
    session = FakeSession("run-a", ["group_clock"], opened)
    publisher_factory, publishers = make_publishers()

    with pytest.raises(ClockNotLive, match="TWIN_CLOCK_START=now"):
        await asyncio.wait_for(link_main.run(
            CFG, KEYS, "city-brain-key", ZONES, "fp",
            publisher_factory=publisher_factory,
            reader_factory=lambda url, key: session,
            status_every=999, poll_seconds=0.001, retry_wait_min=0.001, retry_wait_max=0.002), timeout=2)

    assert opened == ["open", "close"]
    assert publishers[0].stopped


async def test_an_exception_group_with_config_error_stops_the_link():
    opened = []
    session = FakeSession("run-a", ["group_config"], opened)
    publisher_factory, publishers = make_publishers()

    with pytest.raises(ConfigError, match="bad config"):
        await asyncio.wait_for(link_main.run(
            CFG, KEYS, "city-brain-key", ZONES, "fp",
            publisher_factory=publisher_factory,
            reader_factory=lambda url, key: session,
            status_every=999, poll_seconds=0.001, retry_wait_min=0.001, retry_wait_max=0.002), timeout=2)

    assert opened == ["open", "close"]
    assert publishers[0].stopped


async def test_a_publisher_that_cannot_be_built_stops_with_a_plain_config_error():
    opened = []
    session = FakeSession("run-a", ["ok", "block"], opened)

    def publisher_factory(cfg, keys):
        raise ValueError("x")

    with pytest.raises(ConfigError, match="Cannot start the Brain link") as error:
        await asyncio.wait_for(link_main.run(
            CFG, KEYS, "city-brain-key", ZONES, "fp",
            publisher_factory=publisher_factory,
            reader_factory=lambda url, key: session,
            status_every=999, poll_seconds=0.001, retry_wait_min=0.001, retry_wait_max=0.002), timeout=2)

    message = str(error.value)
    assert "ValueError" in message
    assert "x" not in message
    assert opened == ["open", "close"]


async def test_a_cancelled_first_health_keeps_the_link_in_first_session_mode(caplog):
    opened = []
    sessions = [
        FakeSession("run-a", ["ok"], opened, health_step="cancel_self"),
        FakeSession("run-b", ["ok", "block"], opened),
    ]
    reader_factory, made = make_sessions(sessions)
    publisher_factory, publishers = make_publishers()
    caplog.set_level(logging.WARNING, logger="twin.brainlink")

    task = asyncio.create_task(link_main.run(
        CFG, KEYS, "city-brain-key", ZONES, "fp",
        publisher_factory=publisher_factory, reader_factory=reader_factory,
        status_every=999, poll_seconds=0.001, retry_wait_min=0.001, retry_wait_max=0.002))

    try:
        await wait_until(lambda: "run-b" in published_run_ids(publishers))
        assert len(made) >= 2
        assert not task.done()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert "AttributeError" not in caplog.text
    assert opened.count("open") == opened.count("close")
    assert publishers[0].stopped
