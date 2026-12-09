"""Guardian bridge: every message it makes from the REAL Guardian's wire format must pass the Brain's own input module.

The city is the real Twin's (tests/twin_bridge/twin_city.json, through the twin bridge's twin/meta). Verdicts are
signed as the Guardian signs them (guardian/src/guardian/trust/signer.py); the first test checks the bridge against
the signed example in the Guardian's Interface Card.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
from pathlib import Path

import pytest

from src.common import config
from src.common.log import EventLogger
from src.guardian_bridge.mapping import GuardianIds
from src.guardian_bridge.service import GuardianBridge, verdict_signature_ok
from src.input.service import InputService
from src.twin_bridge.service import BridgeService
from tests.input.conftest import Bus, Clock

TWIN = json.loads((Path(__file__).parents[1] / "twin_bridge" / "twin_city.json").read_text())
TWIN_KEY = b"test-secret-twin-brain"
GKEY = b"test-secret-guardian-brain"            # guardian-brain (MQTT envelopes)
VKEY = b"test-guardian-verdict-key"             # the Guardian's GUARDIAN_HMAC_KEY (verdict signatures)
CFG = config.load("guardian-bridge")


def signed(v: dict) -> dict:
    """Sign like the Guardian: HMAC-SHA256 over sorted-key JSON without spaces, `signature` excluded."""
    body = {k: x for k, x in v.items() if k != "signature"}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return {**body, "signature": hmac.new(VKEY, text, hashlib.sha256).hexdigest()}


def verdict(sensor_id: str, status: str = "trusted", score: float = 0.95, reasons=(), n: int = 1) -> dict:
    return signed({"verdict_id": f"verdict-{n}", "reading_ref": {"sensor_id": sensor_id, "sequence_no": n},
                   "status": status, "trust_score": score, "reasons": list(reasons), "layer_results": [],
                   "action_taken": None, "threat_level": "normal", "ts": "2026-12-09T10:00:00Z",
                   "expires_at": "2026-12-09T10:00:30Z"})


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def wire(tmp_path, clock):
    """twin bridge (city) + guardian bridge -> (bus) -> the Brain's input module, same clock and keys."""
    bus, brain_bus = Bus(), Bus()
    brain = InputService(brain_bus, hmac_keys={"twin": TWIN_KEY, "guardian": GKEY}, clock=clock,
                         logger=EventLogger(f"in-g-{id(tmp_path)}", str(tmp_path / "in.jsonl")))
    twin = BridgeService(Bus(), key=TWIN_KEY, cfg=copy.deepcopy(config.load("twin-bridge")), clock=clock,
                         logger=EventLogger(f"tb-g-{id(tmp_path)}"))
    twin.load_city(TWIN["nodes"], TWIN["actions"], TWIN["clock"]["run_id"])
    meta = next(p for t, p, *_ in twin._publish.sent if t == "twin/meta")
    brain.handle("twin/meta", meta, True)
    gb = GuardianBridge(bus, key=GKEY, verdict_key=VKEY, cfg=copy.deepcopy(CFG), clock=clock,
                        logger=EventLogger(f"gb-{id(tmp_path)}", str(tmp_path / "gb.jsonl")))

    def flush():
        for topic, payload, _, retain in bus.sent:
            brain.handle(topic, payload, False)
        bus.clear()

    return gb, bus, brain_bus, flush, meta


def errors(brain_bus):
    return brain_bus.on("brain/error")


# --- the Guardian's own example -------------------------------------------------------------

def test_signature_check_matches_the_guardians_interface_card():
    text = (Path(config.BRAIN_ROOT).parent / "guardian" / "INTERFACE.md").read_text()
    block = text[text.index("### 4.2 Verdict"):]
    example = json.loads(block[block.index("```json") + 7: block.index("```", block.index("```json") + 7)])
    assert verdict_signature_ok(example, b"example-guardian-key")
    assert not verdict_signature_ok(example, b"another-key")
    assert not verdict_signature_ok({**example, "status": "trusted"}, b"example-guardian-key")   # tampered


# --- ids ------------------------------------------------------------------------------------

def test_relay_ids_map_to_brain_ids():
    ids = GuardianIds(CFG["sensors"], CFG["zones"])
    assert ids.brain_sensors("cam-trf-01") == ["trf-01-avg-speed", "trf-01-vehicle-count", "trf-01-congestion-index"]
    assert ids.brain_sensors("wl-wat-01") == ["wat-01-water-level"]
    assert ids.brain_sensors("fm-wat-01") == ["wat-01-flow-rate"]
    assert ids.brain_sensors("pm-port-01") == [] and ids.brain_sensors("nonsense") == []
    assert ids.brain_zone("zone-07") == "port" and ids.brain_zone("zone-dip-1-2") == "industrial"


def test_every_relay_sensor_of_the_real_city_is_a_brain_sensor(wire):
    gb, bus, brain_bus, flush, meta = wire
    gb.on_meta(meta)
    # the relay's rule (twin/src/twin/relay/envelope.py): a camera where a node has speed, count and congestion,
    # a water level and a flow meter where it has those sensors
    names = {n["node_id"]: {s["name"] for s in n["sensors"]} for n in TWIN["nodes"]}
    cams = [f"cam-{n.lower()}" for n, s in names.items() if {"vehicle_count", "avg_speed", "congestion_index"} <= s]
    wls = [f"wl-{n.lower()}" for n, s in names.items() if "water_level" in s]
    fms = [f"fm-{n.lower()}" for n, s in names.items() if "flow_rate" in s]
    assert cams and wls
    for gid in cams + wls + fms:
        for sid in gb.map.brain_sensors(gid):
            assert sid in gb.known, f"{gid} -> {sid} is not in the Brain's city"


# --- verdicts -------------------------------------------------------------------------------

def test_camera_verdict_becomes_three_brain_verdicts_accepted_by_the_input(wire):
    gb, bus, brain_bus, flush, meta = wire
    gb.on_meta(meta)
    assert gb.on_ws({"type": "verdict", "verdict": verdict("cam-trf-01")}) == 3
    flush()
    trust = brain_bus.on("brain/internal/trust/")
    assert {t["sensor_id"] for t in trust} == {"trf-01-avg-speed", "trf-01-vehicle-count", "trf-01-congestion-index"}
    assert all(t["verdict"] == "trusted" and t["trust_score"] == 0.95 for t in trust)
    assert errors(brain_bus) == []
    assert brain_bus.on("brain/internal/layer-status/guardian")[-1]["status"] == "online"   # a live verdict


@pytest.mark.parametrize("status,brain", [("untrusted", "rejected"), ("suspect", "suspicious"),
                                          ("unknown", "suspicious")])
def test_guardian_status_maps_to_brain_verdict(wire, status, brain):
    gb, bus, brain_bus, flush, meta = wire
    gb.on_meta(meta)
    gb.on_verdict(verdict("wl-wat-01", status, 0.2, reasons=["rate_of_change", "no_rainfall_corroboration"]))
    flush()
    [t] = brain_bus.on("brain/internal/trust/")
    assert t["sensor_id"] == "wat-01-water-level" and t["verdict"] == brain
    assert "rate_of_change" in t["reason"]
    assert errors(brain_bus) == []


def test_forged_verdict_is_dropped(wire):
    gb, bus, brain_bus, flush, meta = wire
    gb.on_meta(meta)
    forged = {**verdict("wl-wat-01", "untrusted", 0.1), "status": "trusted"}     # changed after signing
    assert gb.on_verdict(forged) == 0
    assert bus.sent == [] and gb.stats["bad_signature"] == 1


def test_verdicts_wait_for_the_city_description(wire):
    gb, bus, brain_bus, flush, meta = wire
    assert gb.on_verdict(verdict("cam-trf-01")) == 0               # the Brain would refuse unknown ids
    gb.on_meta(meta)
    assert gb.on_verdict(verdict("cam-trf-01", n=2)) == 3


def test_sensor_the_brain_does_not_have_is_not_sent(wire):
    gb, bus, brain_bus, flush, meta = wire
    gb.on_meta(meta)
    assert gb.on_verdict(verdict("wl-zz-99")) == 0
    assert gb.on_verdict(verdict("rg-port-01")) == 0               # a prefix the relay does not use
    assert bus.sent == []


def alert(zone="zone-dip-1-2", kind="coordinated_spoofing", device="cam-trf-01"):
    return {"alert_id": "alert-3f9a1c", "type": kind, "zone_id": zone, "threat_level": "under_attack",
            "suggested_response": "zone under attack: act only on readings corroborated by 2+ sources",
            "evidence": [{"signal": "reading_failed", "device_id": device, "source": device}],
            "ts": "2026-12-09T12:28:32Z"}


def test_alert_becomes_a_red_timeline_event(wire):
    gb, bus, brain_bus, flush, meta = wire
    gb.on_meta(meta)
    assert gb.on_ws({"type": "alert", "alert": alert()}) == 1
    topic = bus.sent[0][0]
    assert topic == "guardian/alert/industrial"                  # the Brain's zone, not the relay's
    flush()
    [ev] = [e for e in brain_bus.on("brain/event") if e["event"] == "guardian_alert"]
    assert "coordinated spoofing in industrial" in ev["summary"] and "trf-01-avg-speed" in ev["summary"]
    assert errors(brain_bus) == []
    assert "guardian_alert" in config.load("timeline")["display"]["error_events"]


def test_alert_without_zone_is_for_the_city(wire):
    gb, bus, brain_bus, flush, meta = wire
    gb.on_meta(meta)
    gb.on_alert({**alert(), "zone_id": None, "type": "compromised_twin", "evidence": []})
    assert bus.sent[0][0] == "guardian/alert/city"
    flush()
    [ev] = [e for e in brain_bus.on("brain/event") if e["event"] == "guardian_alert"]
    assert "compromised twin in the city" in ev["summary"]
    assert errors(brain_bus) == []


def test_alert_waits_for_the_city_description(wire):
    gb, bus, brain_bus, flush, meta = wire
    assert gb.on_alert(alert()) == 0 and bus.sent == []


# --- containment and health ------------------------------------------------------------------

def test_isolated_sensor_is_quarantined_then_released(wire):
    gb, bus, brain_bus, flush, meta = wire
    gb.on_meta(meta)
    rec = {"device_id": "wl-wat-01", "kind": "isolation", "device_type": "sensor", "zone_id": "zone-07",
           "reason": "untrusted: rate_of_change", "since": "2026-12-09T10:00:00Z", "active": True}
    assert gb.on_containment({"active": [rec]}) == 1
    assert gb.on_containment({"active": [rec]}) == 0               # unchanged: nothing new
    assert gb.on_containment({"active": [{**rec, "device_id": "valve-port-12", "device_type": "actuator"}]}) == 1
    flush()                                                        # ^ wl-wat-01 released, the mock name ignored
    q = brain_bus.on("brain/internal/quarantine/")
    assert [(m["device_id"], m["state"]) for m in q] == [("wat-01-water-level", "quarantined"),
                                                         ("wat-01-water-level", "released")]
    assert errors(brain_bus) == []


def test_failed_containment_call_changes_nothing(wire):
    gb, bus, brain_bus, flush, meta = wire
    gb.on_meta(meta)
    gb.on_containment({"active": [{"device_id": "wl-wat-01", "kind": "isolation", "reason": "x", "active": True}]})
    bus.clear()
    assert gb.on_containment(None) == 0 and bus.sent == []        # no answer is not "everything released"


def test_health_becomes_guardian_status_on_change_only(wire):
    gb, bus, brain_bus, flush, meta = wire
    assert gb.on_health({"status": "ok", "twin": "ok"}) == "online"
    gb.on_health({"status": "ok"})
    assert gb.on_health({"status": "degraded", "twin": "degraded"}) == "degraded"
    assert gb.on_health(None) == "offline"
    flush()
    statuses = [m["status"] for m in brain_bus.on("brain/internal/layer-status/guardian")]
    assert statuses == ["online", "degraded", "offline"]
    assert errors(brain_bus) == []


def test_a_restarted_bridge_never_repeats_a_message_id(clock):
    a = GuardianBridge(Bus(), key=GKEY, verdict_key=VKEY, cfg=CFG, clock=clock, logger=EventLogger("gb-a"))
    clock.t += 1
    b = GuardianBridge(Bus(), key=GKEY, verdict_key=VKEY, cfg=CFG, clock=clock, logger=EventLogger("gb-b"))
    assert a.ids.next() != b.ids.next()


def test_launcher_real_guardian_replaces_the_mock_guardian():
    import argparse

    import run
    cfg = config.load("launch")
    args = argparse.Namespace(mock_llm=False, mocks="all", real_twin=False, real_guardian=True, only=None, without=None)
    mods = run.select(args, cfg)
    assert "guardian" not in mods and mods["guardian-bridge"] == "src.guardian_bridge"
    assert mods["twin"] == "mocks.twin"
