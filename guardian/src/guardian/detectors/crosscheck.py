"""L5 corroboration: do independent, currently self-consistent sensors in this or adjacent zones agree?

Runs only for notable readings, readings L4 flagged, or every reading in a zone under tightened thresholds."""

from __future__ import annotations

import operator
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from guardian.config import Condition, Crosschecks, Thresholds
from guardian.detectors.base import L5, fail, ok
from guardian.ingest.state_store import SensorState, StateStore
from guardian.models import LayerResult, Reading, Status

CMP: dict[str, Callable[[Any, Any], bool]] = {
    ">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le, "==": operator.eq, "!=": operator.ne,
}


def condition_holds(c: Condition, value: dict[str, Any], prev: dict[str, Any] | None) -> bool:
    x = value.get(c.field)
    if x is None:
        return False
    if c.op == "in":
        return x in c.value
    if c.op == "dev":
        return isinstance(x, int | float) and abs(x - (c.center or 0)) > c.value
    if c.op == "jump_pct":
        p = (prev or {}).get(c.field)
        return isinstance(p, int | float) and p > 0 and abs(x - p) / p * 100 > c.value
    return CMP[c.op](x, c.value)


class CrosscheckDetector:
    layer = L5

    def __init__(self, state: StateStore, t: Thresholds, cc: Crosschecks,
                 is_contained: Callable[[str], bool]) -> None:
        self.state, self.t, self.cc, self.is_contained = state, t, cc, is_contained
        self._traffic_pending_cycles: dict[str, tuple[int, int]] = {}

    def in_event(self, sensor_type: str, value: dict[str, Any], prev: dict[str, Any] | None) -> bool:
        return any(condition_holds(c, value, prev) for c in self.t.events.get(sensor_type, []))

    def is_notable(self, r: Reading) -> bool:
        s = self.state.get(r.sensor_id)
        prev = s.history[-1].value if s and s.history else None
        return self.in_event(r.sensor_type, r.value, prev)

    def rule_key(self, r: Reading) -> str:
        if r.sensor_type == "emergency_call":
            return f"emergency_call:{r.value.get('incident_type')}"
        return r.sensor_type

    def _source_ok(self, s: SensorState, ts: datetime) -> bool:
        v = s.latest_verdict
        if s.stale or v is None or s.latest_reading is None or self.is_contained(s.sensor_id):
            return False
        if v.sequence_no != s.latest_reading.sequence_no:
            return False
        if abs((ts - s.latest_reading.ts).total_seconds()) > self.cc.corroboration_window_s:
            return False
        # trusted, or self-consistent and merely awaiting corroboration itself (avoids event deadlock)
        return v.status == Status.trusted or (v.self_consistent and v.status != Status.untrusted)

    def _traffic_trend(self, s: SensorState) -> bool:
        latest = s.latest_reading
        if latest is None:
            return False
        start = latest.ts - timedelta(seconds=self.cc.traffic_trend_window_s)
        baseline = next((entry for entry in s.history
                         if entry.status == Status.trusted and start <= entry.ts < latest.ts), None)
        if baseline is None:
            return False

        fields = self.t.fields.get("traffic_camera", {})
        current = latest.value
        previous = baseline.value
        values = ("vehicle_count", "avg_speed_kmh", "congestion_score")
        missing = [name for name in values if name not in fields]
        if missing:
            joined = ", ".join(missing)
            raise ValueError(
                f"traffic corroboration requires thresholds.fields.traffic_camera fields: {joined}"
            )
        if any(not isinstance(current.get(name), int | float) or isinstance(current.get(name), bool)
               or not isinstance(previous.get(name), int | float) or isinstance(previous.get(name), bool)
               for name in values):
            return False
        sigma = self.cc.traffic_trend_sigma
        return (
            current["vehicle_count"] - previous["vehicle_count"]
            >= fields["vehicle_count"].noise_floor * sigma
            and previous["avg_speed_kmh"] - current["avg_speed_kmh"]
            >= fields["avg_speed_kmh"].noise_floor * sigma
            and current["congestion_score"] - previous["congestion_score"]
            >= fields["congestion_score"].noise_floor * sigma
        )

    def check(self, r: Reading, claim_event: bool) -> tuple[list[LayerResult], int]:
        """Returns results and the number of distinct agreeing sources."""
        zones = {r.zone_id, *self.cc.adjacency.get(r.zone_id, [])}
        rules = self.cc.rules.get(self.rule_key(r), [])
        votes: list[tuple[str, str, bool]] = []  # (key, voter, agrees)
        # Recent traffic-camera readings may precede the target's event timestamp while the peer reports next.
        pending: set[str] = set()
        for src in rules:
            if src.sensor_type == "emergency_call":
                if r.sensor_type != "emergency_call":
                    continue
                kind, caller = r.value.get("incident_type"), r.value.get("caller_id")
                for z in zones:
                    for ts, call_id, other, other_kind in self.state.zone_calls.get(z, []):
                        if (other != caller and other_kind == kind and call_id != r.value.get("call_id")
                                and abs((r.ts - ts).total_seconds()) <= self.cc.corroboration_window_s):
                            votes.append((src.key, f"caller:{other}", True))
                continue
            if (r.sensor_type == "traffic_camera" and src.sensor_type == "traffic_camera"
                    and r.sensor_id in self.cc.traffic_camera_neighbors):
                peers = self.cc.traffic_camera_neighbors[r.sensor_id]
                sources = [s for peer in dict.fromkeys(peers)
                           if (s := self.state.get(peer)) is not None and s.sensor_type == src.sensor_type]
            else:
                sources = self.state.in_zones(zones, src.sensor_type)
            for s in sources:
                if s.sensor_id == r.sensor_id or not self._source_ok(s, r.ts):
                    continue
                assert s.latest_reading is not None
                prev = s.history[-2].value if len(s.history) >= 2 else None
                event = self.in_event(s.sensor_type, s.latest_reading.value, prev)
                if r.sensor_type == "traffic_camera" and src.sensor_type == "traffic_camera":
                    event = event or self._traffic_trend(s)
                if src.presence_only and not event:
                    continue
                agrees = event == claim_event
                timestamp_lag = (r.ts - s.latest_reading.ts).total_seconds()
                if (claim_event and not agrees and r.sensor_type == "traffic_camera"
                        and src.sensor_type == "traffic_camera"
                        and self.cc.traffic_pending_min_lag_s <= timestamp_lag
                        <= self.cc.traffic_pending_window_s):
                    pending.add(s.sensor_id)
                votes.append((src.key, s.sensor_id, agrees))
        # one voice per independent voter (a sensor may serve several keys): majority of its own votes
        voters: dict[str, list[bool]] = {}
        for _, who, agrees in votes:
            voters.setdefault(who, []).append(agrees)
        agree_n = sum(1 for v in voters.values() if sum(v) * 2 > len(v))
        disagree_n = len(voters) - agree_n
        summary = f"{agree_n} agree / {disagree_n} disagree of {len(voters)} independent sources"
        if len(voters) < self.cc.min_sources:
            self._traffic_pending_cycles.pop(r.sensor_id, None)
            return [fail(L5, "low", "insufficient_corroboration",
                         f"{summary}; need {self.cc.min_sources} trusted independent sources")], agree_n
        if agree_n > disagree_n:
            self._traffic_pending_cycles.pop(r.sensor_id, None)
            return [ok(L5, summary, reason="corroborated")], agree_n
        if agree_n == disagree_n:
            self._traffic_pending_cycles.pop(r.sensor_id, None)
            return [fail(L5, "low", "corroboration_inconclusive", summary)], agree_n
        # Defer only while every disagreeing road peer has a recent earlier-timestamp sample. A caught-up
        # disagreeing peer remains a strong fail.
        disagreeing = [who for who, vs in voters.items() if sum(vs) * 2 <= len(vs)]
        if (r.sensor_type == "traffic_camera" and r.sensor_id in self.cc.traffic_camera_neighbors
                and disagreeing and all(who in pending for who in disagreeing)):
            cycle = self._pending_traffic_cycle(r)
            if cycle <= self.cc.traffic_pending_max_cycles:
                return [fail(L5, "low", "neighbour_corroboration_pending",
                             f"{summary}; recent neighbor samples lag the target (cycle {cycle}/"
                             f"{self.cc.traffic_pending_max_cycles})")], agree_n
            return [fail(L5, "hard", "neighbour_corroboration_timeout",
                         f"{summary}; traffic neighbor lag persisted for {cycle} consecutive target cycles")], agree_n
        else:
            self._traffic_pending_cycles.pop(r.sensor_id, None)
        if r.sensor_type == "traffic_camera":
            self._traffic_pending_cycles.pop(r.sensor_id, None)
        bad_keys = list(dict.fromkeys(k for k, _, a in votes if not a))
        return [fail(L5, "strong", f"no_{k}_corroboration", summary) for k in bad_keys], agree_n

    def _pending_traffic_cycle(self, r: Reading) -> int:
        if r.sequence_reset:
            self._traffic_pending_cycles.pop(r.sensor_id, None)
        previous = self._traffic_pending_cycles.get(r.sensor_id)
        if previous is None:
            cycles = 1
        elif previous[0] == r.sequence_no:
            return previous[1]
        elif previous[0] + 1 == r.sequence_no:
            cycles = previous[1] + 1
        else:
            cycles = 1
        self._traffic_pending_cycles[r.sensor_id] = (r.sequence_no, cycles)
        return cycles
