"""The link's loop: read the Twin, translate, seal and publish to the Brain.

The network is kept behind two small interfaces so the loop can be tested with fakes:
a reader with ``async readings()`` (the relay's TwinReader) and a publisher with
``async publish(Message)``. The loop itself knows nothing about MQTT.

Order matters. The Brain first learns the city from one retained ``twin/meta``; only then
does it receive readings. A batch is checked against our wall clock: when more than half of its
readings are off the clock, the Twin is not on the live clock and nothing from that batch is sent.
On the first such batch the link stops with a clear message; on a later one it logs a warning and
carries on. A batch with only a few late readings is sent in full: late readings keep their own
timestamp and reading id, so the Brain can refuse them and show them on its timeline. Each late
reading is sent once per device.

A publisher error is counted, never fatal: the rest of the batch and the next poll continue.
A reader error is retried with a growing wait by ``run_forever``; only ``ClockNotLive`` stops it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from . import translate
from .config import BrainlinkConfig
from .seal import seal_multi
from .translate import SensorFact, city_message, reading_message

log = logging.getLogger("twin.brainlink")


class ClockNotLive(Exception):
    """The Twin is not running on the live wall clock; its readings would be stale."""


@dataclass(frozen=True, slots=True)
class Message:
    topic: str
    payload: str
    qos: int
    retain: bool


class Publisher(Protocol):
    async def publish(self, message: Message) -> None: ...


def _seconds(value: float | int | datetime) -> float:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    return float(value)


def _timestamp(value: Any) -> float | None:
    """Epoch seconds for an RFC 3339 timestamp, or None when it cannot be read."""
    if isinstance(value, datetime):
        return _seconds(value)
    if not isinstance(value, str):
        return None
    try:
        return _seconds(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except ValueError:
        return None


def _iso(value: float | int | datetime) -> str:
    moment = value if isinstance(value, datetime) else datetime.fromtimestamp(_seconds(value), timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class LinkRunner:
    """Reads the Twin and publishes the Brain's sealed messages.

        async with TwinReader(url, city_brain_key) as twin:
            await LinkRunner(twin, publisher, cfg, keys, node_zones).run_forever(1.0)
    """

    def __init__(
        self,
        reader: Any,
        publisher: Publisher,
        cfg: BrainlinkConfig,
        keys: Mapping[str, bytes],
        node_zones: Mapping[str, str] | tuple[Mapping[str, str], str],
        now: Callable[[], float] = time.time,
    ):
        self.reader, self.publisher, self.cfg = reader, publisher, cfg
        self.keys = dict(keys)
        if isinstance(node_zones, tuple) and len(node_zones) == 2 and isinstance(node_zones[0], Mapping):
            node_zones = node_zones[0]                       # relay.city.node_zones() also returns a fingerprint
        self.node_zones = dict(node_zones)
        self._now = now
        self._start_ms = int(_seconds(now()) * 1000)
        self._counter = 0
        self._seq: dict[str, int] = {}
        self._last_tick: dict[str, int] = {}
        self._last_late_key: dict[Any, Any] = {}
        self._sent = 0
        self._late_sent = 0
        self._city_published = False
        self._stale_blocked = 0
        self._publish_errors = 0
        self._run_id: str | None = None
        self._last_batch_tick: int | None = None
        self._observed: dict[str, tuple[float, float]] = {}
        self._first_batch = True

    # ------------------------------------------------------------------ what the link reports about itself
    def stats(self) -> dict[str, Any]:
        return {
            "sent": self._sent,
            "skipped": Counter(translate.SKIPPED),
            "city_published": self._city_published,
            "last_tick": self._last_batch_tick,
            "stale_blocked": self._stale_blocked,
            "late_sent": self._late_sent,
            "publish_errors": self._publish_errors,
            "observed_range": {kind: {"min": low, "max": high} for kind, (low, high) in self._observed.items()},
        }

    # ------------------------------------------------------------------ one batch
    async def run_once(self) -> int:
        """Read one batch and publish what it contains. Returns the readings sent."""
        return await self.handle_batch(await self.reader.readings())

    async def handle_batch(self, batch: Mapping[str, Any]) -> int:
        readings = [reading for reading in (batch.get("readings") or []) if isinstance(reading, Mapping)]
        if not readings:                                     # an empty batch changes nothing
            return 0

        run_id = batch.get("run_id")
        tick = batch.get("tick")
        if tick is None:
            tick = max((reading.get("tick", 0) for reading in readings), default=None)
        if self._run_id is not None and (
                run_id != self._run_id
                or (tick is not None and self._last_batch_tick is not None and tick < self._last_batch_tick)):
            self._last_tick.clear()                          # a new run, or the same run id restarted lower
        self._run_id = run_id
        if tick is not None:
            self._last_batch_tick = tick

        tolerance = float(getattr(self.cfg, "clock_tolerance_s", 2.0))
        current = _seconds(self._now())
        late = [self._is_late(reading, current, tolerance) for reading in readings]
        if sum(late) * 2 > len(readings):                    # more than half: the Twin is not on the live clock
            self._stale_blocked += 1
            if self._first_batch:
                raise ClockNotLive("Start the Twin with TWIN_CLOCK_START=now")
            log.warning("Brain link skipped a stale batch: more than half its readings are off the live clock")
            return 0
        self._first_batch = False

        if self.cfg.publish_city and not self._city_published:
            await self._publish_city(readings)
            if not self._city_published:                     # never put a reading before the city
                return 0

        sent = 0
        for reading, is_late in zip(readings, late):
            if await self._send_reading(reading, late=is_late):
                sent += 1
        return sent

    # ------------------------------------------------------------------ pieces of one batch
    @staticmethod
    def _is_late(reading: Mapping[str, Any], current: float, tolerance: float) -> bool:
        moment = _timestamp(reading.get("timestamp"))        # an unreadable timestamp is not late
        return moment is not None and abs(moment - current) > tolerance

    @staticmethod
    def _late_key(reading: Mapping[str, Any]) -> Any:
        reading_id = reading.get("reading_id")
        if reading_id is not None:
            return ("reading_id", reading_id)
        return ("tick", reading.get("tick"), reading.get("timestamp"))

    async def _publish_city(self, readings: list[Mapping[str, Any]]) -> None:
        zones = sorted({zone for zone in self.node_zones.values() if isinstance(zone, str)})
        sensors = [
            SensorFact(str(reading["node_id"]), self.node_zones[reading["node_id"]], str(reading["sensor"]))
            for reading in readings
            if reading.get("node_id") in self.node_zones and reading.get("sensor") is not None
        ]
        timestamp = next((reading["timestamp"] for reading in readings if reading.get("timestamp")), None)
        if timestamp is None:
            timestamp = _iso(self._now())
        body = city_message(zones, sensors, [], self.cfg, self._next_id(), timestamp)
        self._city_published = await self._publish(Message("twin/meta", seal_multi(body, self.keys), 1, True))

    async def _send_reading(self, reading: Mapping[str, Any], late: bool = False) -> bool:
        device = reading.get("device_id")
        if device is None:
            device = (reading.get("node_id"), reading.get("sensor"), reading.get("channel"))
        tick = reading.get("tick")
        late_key = self._late_key(reading) if late else None
        if late:
            if self._last_late_key.get(device) == late_key:  # this late reading was already sent
                return False
        elif tick is not None and device is not None:
            last = self._last_tick.get(device)
            if last is not None and tick <= last:            # already sent, or an older tick
                return False

        built = reading_message(reading, self.node_zones.get(reading.get("node_id"), ""),
                                self.cfg, 0, "")
        if built is None:                                    # translate counted why it was skipped
            return False
        topic, body = built

        body["seq"] = self._next_seq(body["sensor_id"])
        body["id"] = self._next_id()
        self._observe(body["type"], body["value"])

        sent = await self._publish(Message(topic, seal_multi(body, self.keys), 0, False))
        if sent:
            self._sent += 1
            if late:
                self._late_sent += 1
                self._last_late_key[device] = late_key
            elif tick is not None and device is not None:
                self._last_tick[device] = tick
        return sent

    async def _publish(self, message: Message) -> bool:
        try:
            await self.publisher.publish(message)
        except Exception as exc:                             # one bad publish must not stop the link
            self._publish_errors += 1
            log.warning("Brain publish failed for %s (%s)", message.topic, type(exc).__name__)
            return False
        return True

    def _next_seq(self, sensor_id: str) -> int:
        now_ms = int(_seconds(self._now()) * 1000)
        last = self._seq.get(sensor_id)
        seq = now_ms if last is None else max(last + 1, now_ms)
        self._seq[sensor_id] = seq
        return seq

    def _next_id(self) -> str:
        counter = self._counter
        self._counter = counter + 1
        return f"tw-{self._start_ms}-{counter}"

    def _observe(self, sensor_type: str, value: float) -> None:
        low, high = self._observed.get(sensor_type, (value, value))
        self._observed[sensor_type] = (min(low, value), max(high, value))

    def forget_city(self) -> None:
        """The broker connection was made again: send the city once more before the next reading.

        A broker that restarted keeps nothing, so without this the Brain would receive readings
        for sensors it never heard of (E_UNKNOWN_ID).
        """
        self._city_published = False

    # ------------------------------------------------------------------ the loop
    async def run_forever(self, poll_seconds: float = 1.0) -> None:
        """Poll forever. Reader errors are retried with a growing wait; only ClockNotLive stops."""
        wait = 1.0
        while True:
            try:
                await self.run_once()
            except ClockNotLive:
                raise
            except asyncio.CancelledError:
                raise
            except Exception as exc:                         # Twin down, restarting or refused us: wait and retry
                log.warning("Brain link reader failed (%s: %s)", type(exc).__name__, str(exc)[:120])
                await asyncio.sleep(wait)
                wait = min(wait * 2, 10.0)
                continue
            wait = 1.0
            await asyncio.sleep(poll_seconds)
