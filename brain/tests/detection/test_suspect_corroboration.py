"""A Guardian `suspect` reading counted fully when other nodes corroborate it (suspect_corroboration).

The real Twin's city (tests/twin_bridge/twin_city.json, through the twin bridge's twin/meta): TRF-01 and TRF-07 are two
traffic nodes of `industrial`, linked in the Twin's graph. The Twin's real jam spreads to linked nodes on purpose
(twin/README.md: "a real jam also moves its neighbours"). Live run 2026-12-09 with the real Guardian and a 60-tick
ramp: cam-trf-01 stayed `suspect` (0.5, zone-wide vote 0 agree / 7 disagree) for the whole jam, and the Brain's
confidence stayed at about 0.48, just under the 0.5 needed to open: no incident.
"""

from __future__ import annotations

import copy
import json
import random
from pathlib import Path

import pytest
import yaml

from src.common import config
from src.common.envelope import parse_envelope
from src.common.ids import node_of
from src.common.log import EventLogger
from src.detection.service import DetectionService
from src.twin_bridge.mapping import brain_id
from src.twin_bridge.service import BridgeService

from tests.detection.conftest import TOPICS, Bus, Clock, iso

TWIN = json.loads((Path(__file__).parents[1] / "twin_bridge" / "twin_city.json").read_text())
OVERLAYS = Path(config.BRAIN_ROOT) / "config" / "overlays"
# The live run of 9 Dec 23:24 (Twin log): TRF-01 congestion 41.7 -> 91 %, speed 35.7 -> 8 km/h; TRF-07, linked,
# congestion 32.5 -> 62 %, speed 35 -> 24 km/h; both over a 60-tick ramp.
JAM = {"trf-01": {"avg-speed": 0.23, "vehicle-count": 1.8, "congestion-index": 2.2},     # the jammed node
       "trf-07": {"avg-speed": 0.69, "vehicle-count": 1.3, "congestion-index": 1.9}}     # a linked node it spreads to
RAMP = 60


def real_meta() -> dict:
    sent = []
    b = BridgeService(lambda t, p, q, r: sent.append((t, p)), key=b"k" * 16,
                      cfg=copy.deepcopy(config.load("twin-bridge")), logger=EventLogger("tb-sc"))
    b.load_city(TWIN["nodes"], TWIN["actions"], TWIN["clock"]["run_id"])
    body = json.loads(parse_envelope(next(p for t, p in sent if t == "twin/meta")).body)
    return {"id": "in-meta", "timestamp": "2026-12-09T10:00:00.000Z", "correlation_id": "twin-meta", **body}


META = real_meta()
SCALE = {name: float(spec.get("scale", 1)) for name, spec in config.load("twin-bridge")["sensors"].items()}
BASE = {}
for r in TWIN["readings"]["readings"]:
    name = r["device_id"].split(".", 1)[1]
    if r["channel"] is None and name in SCALE and r["value"] is not None:
        BASE[brain_id(r["device_id"])] = float(r["value"]) * SCALE[name]


def cfg_with(min_nodes: int) -> dict:
    cfg = copy.deepcopy(config.load("detection"))
    cfg["logging"] = {"file": None, "level": "ERROR"}
    for overlay in ("real-twin", "real-guardian"):
        cfg = config.merge(cfg, yaml.safe_load((OVERLAYS / overlay / "detection.yaml").read_text()))
    cfg["suspect_corroboration"]["min_nodes"] = min_nodes
    return cfg


class RealCity:
    def __init__(self, cfg: dict, clock: Clock, bus: Bus):
        self.clock, self.rng, self.n = clock, random.Random(7), 0
        self.s = DetectionService(bus, clock=clock, det_cfg=cfg, logger=EventLogger("det-sc", None, "ERROR"))
        self.s.handle(TOPICS["meta"]["topic"], json.dumps(META), True)
        self.factor: dict[str, float] = {}
        self.sensors = [s for s in META["sensors"] if s["sensor_id"] in BASE]

    def verdict(self, sensor_id: str, verdict: str, score: float) -> None:
        msg = {"id": f"in-t-{sensor_id}-{self.n}", "timestamp": iso(self.clock.t), "correlation_id": "x",
               "sensor_id": sensor_id, "verdict": verdict, "trust_score": score, "reason": "test"}
        self.s.handle(TOPICS["trust"]["topic"].format(sensor_id=sensor_id), json.dumps(msg), False)

    def verdict_node(self, node: str, verdict: str, score: float) -> None:
        for s in self.sensors:
            if node_of(s["sensor_id"]) == node:
                self.verdict(s["sensor_id"], verdict, score)

    def step(self, ticks: int = 1) -> None:
        for _ in range(ticks):
            self.n += 1
            self.clock.t += 1.0
            for d in self.sensors:
                sid = d["sensor_id"]
                v = BASE[sid] * self.factor.get(sid, 1.0) * (1 + self.rng.uniform(-0.003, 0.003))
                v = max(d["min"], min(d["max"], v))
                msg = {"id": f"in-{self.n}-{sid}", "timestamp": iso(self.clock.t), "correlation_id": f"twin-{self.n}-{sid}",
                       "sensor_id": sid, "zone_id": d["zone_id"], "type": d["type"], "value": round(v, 3), "unit": d["unit"]}
                self.s.handle(TOPICS["reading"]["topic"], json.dumps(msg))
            self.s.tick()

    def jam(self, progress: float, nodes=("trf-01", "trf-07")) -> None:
        """The jam at `progress` (0 = calm, 1 = full): factors move linearly, as the Twin's ramp."""
        for node in nodes:
            for part, f in JAM[node].items():
                self.factor[f"{node}-{part}"] = 1 + (f - 1) * min(1.0, progress)


def run_jam(min_nodes: int, nodes=("trf-01", "trf-07"), trf07_verdict="trusted") -> tuple[Bus, RealCity]:
    """Calm 120 s, a 60-tick ramp, then 60 s held. Fresh verdicts every 5 s as the relay sends them: TRF-01 `suspect`
    from halfway through the ramp (live: 54 s in), TRF-07 as given."""
    clock, bus = Clock(), Bus()
    city = RealCity(cfg_with(min_nodes), clock, bus)
    for s in city.sensors:
        city.verdict(s["sensor_id"], "trusted", 1.0)
    city.step(120)                                     # calm: baselines learned
    for tick in range(RAMP + 60):
        city.jam((tick + 1) / RAMP, nodes)
        city.step(1)
        if tick % 5 == 4:
            city.verdict_node("trf-01", "suspicious" if tick >= RAMP // 2 else "trusted",
                              0.5 if tick >= RAMP // 2 else 1.0)
            city.verdict_node("trf-07", trf07_verdict, {"trusted": 1.0, "suspicious": 0.5, "rejected": 0.0}[trf07_verdict])
    return bus, city


def test_the_snapshot_has_two_linked_traffic_nodes_in_industrial():
    nodes = {n["node_id"]: n for n in TWIN["nodes"]}
    assert "TRF-07" in nodes["TRF-01"]["neighbours"] and nodes["TRF-01"]["zone"] == nodes["TRF-07"]["zone"] == "industrial"
    assert {"trf-01-avg-speed", "trf-07-avg-speed"} <= set(BASE)


def test_without_corroboration_a_suspect_jam_does_not_open():
    """The live run of 9 Dec: the Guardian's `suspect` halves the evidence, the jam stays under the threshold."""
    bus, _ = run_jam(min_nodes=0)
    assert bus.incidents(status="opened", type="traffic_jam", zone_id="industrial") == []


def test_the_linked_node_is_learned_as_normal_during_a_slow_ramp():
    """Why corroboration cannot rely on 'abnormal': the Brain never flags TRF-07 during the ramp (as live)."""
    bus, city = run_jam(min_nodes=0)
    assert not any(city.s.sensors[f"trf-07-{p}"].abnormal for p in ("avg-speed", "congestion-index"))
    assert city.s.sensors["trf-01-avg-speed"].abnormal


def test_suspect_corroborated_by_a_linked_node_opens_the_jam():
    bus, city = run_jam(min_nodes=2)
    [inc] = bus.incidents(status="opened", type="traffic_jam", zone_id="industrial")
    ids = {e["source_id"] for e in inc["evidence"]}
    assert ids & {"trf-01-avg-speed", "trf-01-congestion-index"}
    assert ids & {"trf-07-congestion-index", "trf-07-avg-speed", "trf-07-vehicle-count"}   # the agreeing node is shown
    assert ("industrial", "traffic_jam") in city.s._corroborated
    assert bus.incidents(type="accident") == []                     # no-call cap kept
    moved = {sid for sid in ids if not sid.startswith(("trf-01", "trf-07"))}
    assert moved == set(), f"only traffic sensors back a traffic jam, not {moved}"


def test_water_moving_in_the_zone_does_not_back_a_traffic_jam():
    """Live run 2026-12-09 23:52: sh-03-flow-rate (a pumping station in industrial) was counted for the jam."""
    from src.detection.service import DetectionService
    sc = cfg_with(2)
    own = set(sc["incidents"]["traffic_jam"]["sensors"])
    assert "water_flow" not in own and {"traffic_speed", "traffic_density"} <= own


def test_two_suspect_nodes_also_corroborate_each_other():
    bus, _ = run_jam(min_nodes=2, trf07_verdict="suspicious")
    assert len(bus.incidents(status="opened", type="traffic_jam", zone_id="industrial")) == 1


def test_a_lone_suspect_node_is_not_corroborated():
    """Only TRF-01 moves (a fake value on one node): no second node agrees, so `suspect` stays half weight."""
    bus, _ = run_jam(min_nodes=2, nodes=("trf-01",))
    assert bus.incidents(status="opened", type="traffic_jam", zone_id="industrial") == []


def test_a_rejected_node_never_corroborates():
    bus, _ = run_jam(min_nodes=2, trf07_verdict="rejected")
    assert bus.incidents(status="opened", type="traffic_jam", zone_id="industrial") == []


def test_real_guardian_overlay_turns_corroboration_on(monkeypatch):
    monkeypatch.setenv("BRAIN_CONFIG_OVERLAY", "config/overlays/real-guardian")
    config.load.cache_clear()
    try:
        sc = config.load("detection")["suspect_corroboration"]
        assert sc["min_nodes"] == 2 and "traffic_speed" in sc["types"]
        assert config.load("safety")["s8_suspect_min_nodes"] == 2
    finally:
        monkeypatch.delenv("BRAIN_CONFIG_OVERLAY")
        config.load.cache_clear()


@pytest.mark.parametrize("sid,node", [("trf-01-avg-speed", "trf-01"), ("wat-01-water-level", "wat-01"),
                                      ("sh-05-congestion-index", "sh-05"), ("call-1", "call-1")])
def test_node_of(sid, node):
    assert node_of(sid) == node
