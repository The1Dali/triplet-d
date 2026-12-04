"""Our readings -> the Guardian's signed reading envelopes (Interface Card 1.0, sections 3 and 4.1).

What converts cleanly, and only that, is sent:
    traffic_camera  one per traffic node: vehicle_count (cars/min, whole number), avg_speed_kmh, congestion_score
                    (our congestion_index is 0 to 100 percent, his score is 0 to 1)
    water_level     one per water node: level_m (our water_level is cm)
    flow_meter      one per water node: flow_rate_m3s (our flow_rate is L/s)
Not sent: air quality and power (his fields need values we do not have: an index, a smoke flag, a capacity), emergency calls
(ours are counts per minute, his are single calls), and anything the Guardian has no sensor type for (rain, grid frequency).
Nothing is invented: a node whose reading is missing (null) gets no envelope for that tick, an unmapped zone gets none, and
values are passed on exactly as the sensor REPORTED them, so a faked reading reaches the Guardian to be judged by him.
Resolution after conversion: water level 0.01 cm, flow 0.1 L/s (four decimals in his units, so numbers print the same way
in every language).

The signature: HMAC-SHA256 over the envelope without its `hmac` field, written with sorted keys and no spaces. His card
gives a worked example (key `example-twin-key`); tests/test_relay_envelope.py checks that this code reproduces it.
"""
import hashlib
import hmac
import json
import logging
import math
from datetime import datetime, timezone
from typing import Any

from .config import RelayConfig

log = logging.getLogger("twin.relay")


def canonical(obj: dict[str, Any]) -> str:
    """The exact text that is signed: sorted keys, no whitespace, UTF-8 characters left as they are."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sign(obj: dict[str, Any], key: str) -> str:
    """hex(HMAC-SHA256(key, canonical(obj))). `obj` must not contain the `hmac` field yet."""
    return hmac.new(key.encode("utf-8"), canonical(obj).encode("utf-8"), hashlib.sha256).hexdigest()


def verify(envelope: dict[str, Any], key: str) -> bool:
    """What the Guardian does with what it receives: drop `hmac`, canonicalise the rest, compare in constant time."""
    body = {k: v for k, v in envelope.items() if k != "hmac"}
    return hmac.compare_digest(sign(body, key), str(envelope.get("hmac", "")))


def _whole_second(timestamp: str) -> str:
    """2026-10-05T08:00:07.071Z -> 2026-10-05T08:00:07Z (cut, never rounded up, so it can never be in the future)."""
    moment = datetime.fromisoformat(timestamp).astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _plain(value: float) -> float:
    """Four decimals at most, so every language prints the number in plain decimal notation (no 1e-07)."""
    return round(float(value), 4)


class EnvelopeBuilder:
    """Turns the readings of one tick into envelopes. Keeps a sequence number per sensor, as the Guardian requires.

    `sequence_no` counts up by one per sensor from 1. The first envelope of a sensor after this builder started (or after
    the Twin began a new run) carries `sequence_reset: true`, the Guardian's rule for a restart. A tick that was already
    sent is not sent again, and a sensor is sent only as often as its interval in config/relay.yaml says.

    A restarted Twin keeps its run id but starts again at tick 0. The builder sees the tick going backwards and treats
    that like a new run: without this it would drop every reading until the tick passed its old high-water mark.
    """

    def __init__(self, config: RelayConfig, hmac_key: str):
        if not hmac_key:
            raise ValueError("The relay needs TWIN_HMAC_KEY (the secret shared with the Guardian) to sign readings.")
        self.cfg, self._key = config, hmac_key
        self._seq: dict[str, int] = {}
        self._last_tick: dict[str, int] = {}
        self._batch_tick: int | None = None
        self._run_id: str | None = None
        self._reset_pending: set[str] = set()
        self._warned_zones: set[str] = set()
        self._tick_seconds = 1.0
        self.skipped = {"no_value": 0, "unmapped_zone": 0, "already_sent": 0}      # counts for the relay's own log and /health

    def build(self, readings: list[dict[str, Any]], zones: dict[str, str], tick_seconds: float = 1.0) -> list[dict[str, Any]]:
        """`readings`: the `readings` list from get_readings (dicts with run_id, tick, timestamp, node_id, sensor, value).
        `zones`: node id -> OUR zone name (see city.py: the relay builds the city itself and checks its fingerprint).
        `tick_seconds`: simulated length of one tick (the batch says), to turn an interval in seconds into ticks."""
        if not readings:
            return []
        batch_tick = max(r["tick"] for r in readings)
        went_back = self._batch_tick is not None and batch_tick < self._batch_tick          # same run id, tick 0 again: a restart
        if readings[0]["run_id"] != self._run_id or went_back:
            if self._run_id is not None:
                self._reset_pending = set(self._seq)                  # a new run: every known sensor starts over
            self._run_id, self._last_tick = readings[0]["run_id"], {}
        self._batch_tick = batch_tick
        self._tick_seconds = tick_seconds
        by_node: dict[str, dict[str, dict[str, Any]]] = {}
        for r in readings:
            if r.get("channel") is None:
                by_node.setdefault(r["node_id"], {})[r["sensor"]] = r
        out: list[dict[str, Any]] = []
        for node_id in sorted(by_node):
            sensors = by_node[node_id]
            guardian_zone = self.cfg.zones.get(zones.get(node_id, ""))
            for kind, value, used in self._values(sensors):
                if guardian_zone is None:
                    self._count("unmapped_zone", node_id, zones.get(node_id))
                    continue
                if value is None:
                    self.skipped["no_value"] += 1
                    continue
                out_env = self._envelope(kind, node_id, guardian_zone, value, used)
                if out_env is not None:
                    out.append(out_env)
        return out

    # ------------------------------------------------------------------ pieces
    @staticmethod
    def _values(sensors: dict[str, dict[str, Any]]):
        """(kind, value fields or None when something is missing, the readings used) for every envelope this node yields."""
        if {"vehicle_count", "avg_speed", "congestion_index"} <= set(sensors):
            parts = [sensors["vehicle_count"], sensors["avg_speed"], sensors["congestion_index"]]
            if any(p["value"] is None for p in parts):
                yield "traffic_camera", None, parts
            else:
                yield "traffic_camera", {"vehicle_count": int(round(parts[0]["value"])), "avg_speed_kmh": _plain(parts[1]["value"]),
                                         "congestion_score": _plain(parts[2]["value"] / 100.0)}, parts
        if "water_level" in sensors:
            r = sensors["water_level"]
            yield "water_level", None if r["value"] is None else {"level_m": _plain(r["value"] / 100.0)}, [r]
        if "flow_rate" in sensors:
            r = sensors["flow_rate"]
            yield "flow_meter", None if r["value"] is None else {"flow_rate_m3s": _plain(r["value"] / 1000.0)}, [r]

    def _envelope(self, kind: str, node_id: str, zone: str, value: dict[str, Any], used: list[dict[str, Any]]) -> dict[str, Any] | None:
        sensor_id = self.cfg.sensor_ids[kind].format(node=node_id.lower())
        tick = max(r["tick"] for r in used)
        last = self._last_tick.get(sensor_id)
        if last is not None:
            if tick <= last:
                self.skipped["already_sent"] += 1
                return None
            if tick - last < max(1, math.ceil(self.cfg.intervals_seconds[kind] / self._tick_seconds)):
                return None                                          # not due yet: this is the normal rhythm, not a skip
        self._last_tick[sensor_id] = tick
        self._seq[sensor_id] = self._seq.get(sensor_id, 0) + 1
        reset = self._seq[sensor_id] == 1 or sensor_id in self._reset_pending
        self._reset_pending.discard(sensor_id)
        body = {"contract_version": self.cfg.guardian.contract_version, "sensor_id": sensor_id, "sensor_type": kind,
                "zone_id": zone, "timestamp": _whole_second(max(r["timestamp"] for r in used)),
                "sequence_no": self._seq[sensor_id], "value": value, "sequence_reset": reset}
        return {**body, "hmac": sign(body, self._key)}

    def _count(self, why: str, node_id: str, our_zone: str | None) -> None:
        self.skipped[why] += 1
        if (our_zone or "?") not in self._warned_zones:                 # say it once per zone, not once per tick
            self._warned_zones.add(our_zone or "?")
            log.warning("No Guardian zone for our zone %r (node %s): its readings are not sent. Add it to `zones` in config/relay.yaml.",
                        our_zone, node_id)
