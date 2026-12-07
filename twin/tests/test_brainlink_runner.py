"""The Brain link's runner (src/twin/brainlink/runner.py), driven by a fake reader and publisher.

These tests show the loop's own behaviour: order, sealing, sequence numbers, duplicate ticks,
the live-clock guard, skipped readings, publisher failures and the observed ranges. No network,
no broker, no real Twin.
"""
import asyncio
from datetime import datetime, timezone

import pytest

from twin.brainlink import translate
from twin.brainlink.config import load_brainlink_config
from twin.brainlink.runner import ClockNotLive, LinkRunner, Message
from twin.brainlink.seal import open_envelope

CFG = load_brainlink_config()
KEYS = {"brain": b"brain-test-key", "guardian": b"guardian-test-key"}
NOW = 1_760_000_000.0


def iso(seconds=NOW):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def reading(sensor="water_level", value=180.0, node="WAT-02", tick=10, when=NOW, channel=None, device=None):
    return {
        "run_id": "run-1", "reading_id": f"rd-{tick}-{node}.{sensor}", "tick": tick,
        "timestamp": iso(when), "node_id": node, "device_id": device or f"{node}.{sensor}",
        "sensor": sensor, "channel": channel, "value": value, "unit": "cm",
    }


def batch(readings, tick=None, run_id="run-1"):
    if tick is None:
        tick = max((r["tick"] for r in readings), default=0)
    return {"run_id": run_id, "tick": tick, "tick_seconds": 1.0, "readings": readings}


class FakeReader:
    """Returns the batches in order, repeating the last one (the Twin does not move in these tests)."""

    def __init__(self, batches):
        self.batches, self.calls = list(batches), 0

    async def readings(self):
        self.calls += 1
        item = self.batches[min(self.calls - 1, len(self.batches) - 1)]
        if isinstance(item, Exception):
            raise item
        return item


class RecordingPublisher:
    def __init__(self, fail=None):
        self.messages: list[Message] = []
        self.fail = fail

    async def publish(self, message):
        if self.fail is not None and self.fail(message):
            raise RuntimeError("publisher is down")
        self.messages.append(message)


@pytest.fixture(autouse=True)
def clean_skip_counts():
    translate.reset_skipped()


def make_runner(reader, publisher, zones=None, now=lambda: NOW):
    zones = {"WAT-02": "port", "WAT-03": "port"} if zones is None else zones
    return LinkRunner(reader, publisher, CFG, KEYS, zones, now=now)


def body_of(message, layer="brain"):
    return open_envelope(message.payload, KEYS[layer], layer)


def sent_readings(publisher):
    return [message for message in publisher.messages if message.topic.startswith("city/")]


# ------------------------------------------------------------------ order and sealing
async def test_the_city_message_comes_first_retained_at_qos_1_then_the_sealed_reading():
    publisher = RecordingPublisher()
    runner = make_runner(FakeReader([batch([reading()])]), publisher)

    assert await runner.run_once() == 1

    city, water = publisher.messages
    assert city.topic == "twin/meta" and city.qos == 1 and city.retain is True
    meta = body_of(city)
    assert meta["zones"] == [{"zone_id": "port", "name": "port", "type": "port", "exposure": "high"}]
    assert meta["sensors"] == [{"sensor_id": "wat-02-water-level", "zone_id": "port", "type": "water_level",
                                "unit": "m", "min": 0.0, "max": 5.0, "alert": 1.3}]
    assert "actuators" not in meta

    assert water.topic == "city/port/sensor/water_level/wat-02-water-level"
    assert water.qos == 0 and water.retain is False
    for layer in ("brain", "guardian"):
        opened = body_of(water, layer)
        assert opened["sensor_id"] == "wat-02-water-level" and opened["value"] == 1.8 and opened["unit"] == "m"
    assert runner.stats()["city_published"] is True


# ------------------------------------------------------------------ sequence numbers and ids
async def test_seq_strictly_increases_per_sensor_within_and_across_two_runners():
    first_reader = FakeReader([batch([reading(tick=10)]), batch([reading(tick=11)])])
    first_pub = RecordingPublisher()
    first = make_runner(first_reader, first_pub)
    await first.run_once()
    await first.run_once()

    second_pub = RecordingPublisher()
    second = make_runner(FakeReader([batch([reading(tick=12, when=NOW + 5)])]), second_pub, now=lambda: NOW + 5)
    await second.run_once()

    seqs = [body_of(message)["seq"] for message in sent_readings(first_pub) + sent_readings(second_pub)]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)

    ids = [body_of(message)["id"] for message in first_pub.messages + second_pub.messages]
    assert len(set(ids)) == len(ids)
    assert all(body_of(message)["id"].startswith(f"tw-{int(NOW * 1000)}-") for message in first_pub.messages)
    assert all(body_of(message)["id"].startswith(f"tw-{int((NOW + 5) * 1000)}-") for message in second_pub.messages)


async def test_the_same_tick_is_not_sent_twice_for_a_device():
    publisher = RecordingPublisher()
    runner = make_runner(FakeReader([batch([reading(tick=10)])]), publisher)

    assert await runner.run_once() == 1
    assert await runner.run_once() == 0
    assert len(publisher.messages) == 2                       # the city and one reading, nothing more
    assert runner.stats()["sent"] == 1


async def test_a_lower_tick_with_the_same_run_id_is_a_restart_and_is_sent():
    reader = FakeReader([batch([reading(tick=50)], tick=50), batch([reading(tick=3)], tick=3)])
    publisher = RecordingPublisher()
    runner = make_runner(reader, publisher)

    assert await runner.run_once() == 1
    assert await runner.run_once() == 1
    assert len(publisher.messages) == 3


async def test_a_different_run_id_is_a_restart_but_its_repeated_tick_is_not_sent():
    reader = FakeReader([
        batch([reading(tick=50)], tick=50),
        batch([reading(tick=60)], tick=60, run_id="run-2"),
        batch([reading(tick=60)], tick=60, run_id="run-2"),
    ])
    publisher = RecordingPublisher()
    runner = make_runner(reader, publisher)

    assert await runner.run_once() == 1
    assert await runner.run_once() == 1
    assert await runner.run_once() == 0
    assert len(publisher.messages) == 3


# ------------------------------------------------------------------ the live clock
async def test_an_empty_first_batch_changes_nothing_so_the_next_stale_batch_still_stops_the_link():
    publisher = RecordingPublisher()
    runner = make_runner(FakeReader([batch([], tick=0), batch([reading(when=NOW - 30)])]), publisher)

    assert await runner.run_once() == 0
    assert publisher.messages == []
    with pytest.raises(ClockNotLive, match="TWIN_CLOCK_START=now"):
        await runner.run_once()
    assert runner.stats()["stale_blocked"] == 1


async def test_a_reading_thirty_seconds_off_now_sends_nothing_and_stops_the_first_batch():
    publisher = RecordingPublisher()
    runner = make_runner(FakeReader([batch([reading(when=NOW - 30)])]), publisher)

    with pytest.raises(ClockNotLive, match="TWIN_CLOCK_START=now"):
        await runner.run_once()
    assert publisher.messages == []
    assert runner.stats()["stale_blocked"] == 1


async def test_a_later_stale_batch_sends_nothing_but_does_not_stop_the_link():
    reader = FakeReader([batch([reading(tick=10)]), batch([reading(tick=11, when=NOW - 30)])])
    publisher = RecordingPublisher()
    runner = make_runner(reader, publisher)

    assert await runner.run_once() == 1
    before = len(publisher.messages)
    assert await runner.run_once() == 0
    assert len(publisher.messages) == before and runner.stats()["stale_blocked"] == 1


# ------------------------------------------------------------------ skipped readings and failures
async def test_an_unmapped_zone_is_skipped_and_counted():
    publisher = RecordingPublisher()
    runner = make_runner(FakeReader([batch([reading()])]), publisher, zones={})

    assert await runner.run_once() == 0
    assert len(publisher.messages) == 1                       # only the city description
    assert runner.stats()["skipped"]["unknown_zone"] == 1
    assert runner.stats()["sent"] == 0


async def test_a_publisher_that_raises_is_counted_and_the_loop_carries_on():
    readings = [reading(node="WAT-02", device="WAT-02.water_level"),
                reading(node="WAT-03", device="WAT-03.water_level")]
    publisher = RecordingPublisher(fail=lambda message: "wat-02" in message.topic)
    runner = make_runner(FakeReader([batch(readings)]), publisher)

    assert await runner.run_once() == 1
    assert runner.stats()["publish_errors"] == 1
    assert runner.stats()["sent"] == 1
    assert [message.topic for message in publisher.messages] == [
        "twin/meta", "city/port/sensor/water_level/wat-03-water-level"]


async def test_observed_range_reports_the_lowest_and_highest_converted_value_per_type():
    readings = [reading(node="WAT-02", value=180.0, tick=10),
                reading(node="WAT-03", value=210.0, tick=10, device="WAT-03.water_level")]
    runner = make_runner(FakeReader([batch(readings)]), RecordingPublisher())

    await runner.run_once()

    observed = runner.stats()["observed_range"]["water_level"]
    assert isinstance(observed, dict)
    assert observed == {"min": 1.8, "max": 2.1}
    assert observed["min"] == 1.8 and observed["max"] == 2.1


# ------------------------------------------------------------------ the loop
async def test_run_forever_stops_only_on_clock_not_live():
    runner = make_runner(FakeReader([batch([reading(when=NOW - 30)])]), RecordingPublisher())
    with pytest.raises(ClockNotLive):
        await runner.run_forever(0.01)


async def test_run_forever_retries_a_reader_error_with_a_growing_wait(monkeypatch):
    reader = FakeReader([RuntimeError("Twin is down"), batch([reading()])])
    publisher = RecordingPublisher()
    runner = make_runner(reader, publisher)
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr("twin.brainlink.runner.asyncio.sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await runner.run_forever(0.01)

    assert waits == [1.0, 0.01] and len(publisher.messages) == 2


# ------------------------------------------------------------------ the broker connection was made again
async def test_forget_city_sends_the_city_once_more_before_the_next_reading():
    publisher = RecordingPublisher()
    reader = FakeReader([batch([reading(tick=10)]), batch([reading(tick=11)])])
    runner = make_runner(reader, publisher)
    await runner.run_once()
    runner.forget_city()
    await runner.run_once()
    topics = [message.topic for message in publisher.messages]
    assert topics == ["twin/meta", "city/port/sensor/water_level/wat-02-water-level",
                      "twin/meta", "city/port/sensor/water_level/wat-02-water-level"]
