"""The Brain link's runner (src/twin/brainlink/runner.py), driven by a fake reader and publisher.

These tests show the loop's own behaviour: order, sealing, sequence numbers, duplicate ticks,
the live-clock guard, skipped readings, publisher failures and the observed ranges. No network,
no broker, no real Twin.
"""
import asyncio
import logging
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


def make_runner(reader, publisher, zones=None, now=lambda: NOW, cfg=CFG):
    zones = {"WAT-02": "port", "WAT-03": "port"} if zones is None else zones
    return LinkRunner(reader, publisher, cfg, KEYS, zones, now=now)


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


async def test_with_publish_city_off_no_city_message_is_sent_and_readings_are_not_held_back():
    publisher = RecordingPublisher()
    cfg = CFG.model_copy(update={"publish_city": False})
    runner = make_runner(FakeReader([batch([reading()])]), publisher, cfg=cfg)

    assert await runner.run_once() == 1

    assert [message.topic for message in publisher.messages] == ["city/port/sensor/water_level/wat-02-water-level"]
    assert runner.stats()["city_published"] is False


def test_publish_city_is_on_in_the_shipped_config_file(monkeypatch):
    monkeypatch.delenv("TWIN_BRAINLINK_CONFIG", raising=False)
    assert load_brainlink_config().publish_city is True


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


# ------------------------------------------------------------------ late readings inside a passing batch
async def test_a_batch_with_one_late_reading_is_sent_in_full_with_its_own_timestamp_and_id():
    publisher = RecordingPublisher()
    reader = FakeReader([
        batch([reading(tick=10)]),
        batch([
            reading(tick=11, node="WAT-02", device="WAT-02.water_level"),
            reading(tick=11, node="WAT-03", device="WAT-03.water_level"),
            reading(tick=11, node="WAT-02", sensor="avg_speed", device="WAT-02.avg_speed"),
            reading(tick=5, node="WAT-02", device="WAT-02.water_level", when=NOW - 30),
        ]),
    ])
    runner = make_runner(reader, publisher)

    assert await runner.run_once() == 1
    assert await runner.run_once() == 4

    bodies = [body_of(message) for message in sent_readings(publisher)]
    late = [body for body in bodies if body["correlation_id"] == "rd-5-WAT-02.water_level"]
    assert len(late) == 1
    assert late[0]["timestamp"] == iso(NOW - 30)
    assert runner.stats()["late_sent"] == 1
    assert runner.stats()["stale_blocked"] == 0


async def test_the_same_late_reading_is_not_sent_again_on_the_next_poll():
    late = reading(tick=5, node="WAT-02", device="WAT-02.water_level", when=NOW - 30)
    fresh = reading(tick=11, node="WAT-03", device="WAT-03.water_level")
    reader = FakeReader([batch([reading(tick=10)]), batch([fresh, late]), batch([fresh, late])])
    publisher = RecordingPublisher()
    runner = make_runner(reader, publisher)

    assert await runner.run_once() == 1
    assert await runner.run_once() == 2
    assert await runner.run_once() == 0
    assert runner.stats()["late_sent"] == 1
    assert len(sent_readings(publisher)) == 3


async def test_a_different_late_reading_id_for_the_same_device_is_sent():
    late = reading(tick=5, node="WAT-02", device="WAT-02.water_level", when=NOW - 30)
    other = dict(late, reading_id="rd-late-other")
    fresh = reading(tick=11, node="WAT-03", device="WAT-03.water_level")
    reader = FakeReader([batch([reading(tick=10)]), batch([fresh, late]), batch([fresh, other])])
    publisher = RecordingPublisher()
    runner = make_runner(reader, publisher)

    assert await runner.run_once() == 1
    assert await runner.run_once() == 2
    assert await runner.run_once() == 1
    assert runner.stats()["late_sent"] == 2


async def test_a_later_batch_with_more_than_half_late_sends_nothing_and_warns_once(caplog):
    caplog.set_level(logging.WARNING, logger="twin.brainlink")
    stale = [
        reading(tick=11, node="WAT-02", device="WAT-02.water_level", when=NOW - 30),
        reading(tick=11, node="WAT-03", device="WAT-03.water_level", when=NOW - 30),
        reading(tick=11, node="WAT-02", sensor="avg_speed", device="WAT-02.avg_speed", when=NOW - 30),
        reading(tick=12, node="WAT-03", sensor="avg_speed", device="WAT-03.avg_speed"),
    ]
    publisher = RecordingPublisher()
    runner = make_runner(FakeReader([batch([reading(tick=10)]), batch(stale, tick=12)]), publisher)

    assert await runner.run_once() == 1
    before = len(publisher.messages)
    assert await runner.run_once() == 0
    assert len(publisher.messages) == before
    assert runner.stats()["stale_blocked"] == 1
    assert runner.stats()["late_sent"] == 0
    assert len([record for record in caplog.records if record.levelno == logging.WARNING]) == 1


async def test_a_first_batch_where_every_reading_is_late_stops_the_link():
    readings = [
        reading(tick=11, node="WAT-02", device="WAT-02.water_level", when=NOW - 30),
        reading(tick=11, node="WAT-03", device="WAT-03.water_level", when=NOW - 30),
    ]
    publisher = RecordingPublisher()
    runner = make_runner(FakeReader([batch(readings)]), publisher)

    with pytest.raises(ClockNotLive, match="TWIN_CLOCK_START=now"):
        await runner.run_once()
    assert publisher.messages == []
    assert runner.stats()["stale_blocked"] == 1


async def test_a_first_batch_with_one_late_reading_is_sent_in_full():
    readings = [
        reading(tick=11, node="WAT-02", device="WAT-02.water_level"),
        reading(tick=11, node="WAT-03", device="WAT-03.water_level"),
        reading(tick=11, node="WAT-02", sensor="avg_speed", device="WAT-02.avg_speed"),
        reading(tick=5, node="WAT-03", sensor="avg_speed", device="WAT-03.avg_speed", when=NOW - 30),
    ]
    publisher = RecordingPublisher()
    runner = make_runner(FakeReader([batch(readings)]), publisher)

    assert await runner.run_once() == 4
    assert runner.stats()["late_sent"] == 1
    assert runner.stats()["stale_blocked"] == 0
    assert len(sent_readings(publisher)) == 4


async def test_the_city_after_forget_declares_the_sensor_of_a_late_reading():
    publisher = RecordingPublisher()
    reader = FakeReader([
        batch([reading(tick=10)]),
        batch([
            reading(tick=11, node="WAT-02", device="WAT-02.water_level"),
            reading(tick=5, node="WAT-03", sensor="avg_speed", device="WAT-03.avg_speed", when=NOW - 30),
        ]),
    ])
    runner = make_runner(reader, publisher)

    await runner.run_once()
    runner.forget_city()
    await runner.run_once()

    cities = [message for message in publisher.messages if message.topic == "twin/meta"]
    assert len(cities) == 2
    sensor_ids = [sensor["sensor_id"] for sensor in body_of(cities[-1])["sensors"]]
    assert "wat-03-avg-speed" in sensor_ids
    assert runner.stats()["late_sent"] == 1


async def test_a_late_reading_does_not_raise_the_devices_last_tick():
    publisher = RecordingPublisher()
    reader = FakeReader([
        batch([reading(tick=10, node="WAT-02", device="WAT-02.water_level")]),
        batch([
            reading(tick=15, node="WAT-02", device="WAT-02.water_level", when=NOW - 30),
            reading(tick=15, node="WAT-03", device="WAT-03.water_level"),
        ], tick=15),
        batch([reading(tick=12, node="WAT-02", device="WAT-02.water_level")], tick=16),
    ])
    runner = make_runner(reader, publisher)

    assert await runner.run_once() == 1
    assert await runner.run_once() == 2
    assert await runner.run_once() == 1
    assert any(body_of(message)["correlation_id"] == "rd-12-WAT-02.water_level"
               for message in sent_readings(publisher))
    assert runner.stats()["late_sent"] == 1


async def test_a_late_reading_without_a_reading_id_is_sent_once_by_tick_and_timestamp():
    late = reading(tick=5, node="WAT-02", device="WAT-02.water_level", when=NOW - 30)
    late.pop("reading_id")
    fresh = reading(tick=11, node="WAT-03", device="WAT-03.water_level")
    reader = FakeReader([batch([reading(tick=10)]), batch([fresh, late]), batch([fresh, dict(late)])])
    publisher = RecordingPublisher()
    runner = make_runner(reader, publisher)

    assert await runner.run_once() == 1
    assert await runner.run_once() == 2
    assert await runner.run_once() == 0
    assert runner.stats()["late_sent"] == 1


async def test_a_timestamp_that_cannot_be_read_is_not_late():
    bad = reading(tick=11)
    bad["timestamp"] = "not-a-time"
    publisher = RecordingPublisher()
    runner = make_runner(FakeReader([batch([bad])]), publisher)

    assert await runner.run_once() == 1
    assert runner.stats()["late_sent"] == 0
    assert runner.stats()["stale_blocked"] == 0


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
