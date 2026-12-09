"""Twin bridge: every message it makes from the REAL Twin's data must pass the Brain's own input module.

twin_city.json is a snapshot of the real Twin (list_nodes, list_actions, get_readings, get_clock).
"""

from __future__ import annotations

import asyncio
import copy
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from src.common import config
from src.common.envelope import seal, seal_multi
from src.common.log import EventLogger
from src.input.service import InputService
from src.twin_bridge.mapping import CityMap, CommandError, brain_id
from src.twin_bridge.service import BridgeService, TwinCallError
from tests.input.conftest import Bus, Clock

TWIN = json.loads((Path(__file__).parent / "twin_city.json").read_text())
KEY = b"test-secret-twin-brain"
GKEY = b"test-secret-guardian-brain"
CFG = config.load("twin-bridge")


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def wire(tmp_path, clock):
    """bridge -> (bus) -> Brain input module, with the same clock and keys."""
    bus, brain_bus = Bus(), Bus()
    brain = InputService(brain_bus, hmac_keys={"twin": KEY, "guardian": GKEY}, clock=clock,
                         logger=EventLogger(f"in-{id(tmp_path)}", str(tmp_path / "in.jsonl")))
    bridge = BridgeService(bus, key=KEY, cfg=copy.deepcopy(CFG), clock=clock,
                           logger=EventLogger(f"tb-{id(tmp_path)}", str(tmp_path / "tb.jsonl")))

    def flush():
        for topic, payload, _, retain in bus.sent:
            brain.handle(topic, payload, False)
        bus.clear()

    return bridge, bus, brain_bus, flush


def load(bridge):
    bridge.load_city(TWIN["nodes"], TWIN["actions"], TWIN["clock"]["run_id"])


def _shift(ts: str, seconds: float) -> str:
    t = datetime.fromisoformat(ts.replace("Z", "+00:00")) + timedelta(seconds=seconds)
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def batch(tick, **changes):
    """The snapshot's readings as the Twin would give them at another tick: new reading ids (rd<tick>-...),
    times moved by (tick - 16) s, some values changed: {device_id[#channel]: value}."""
    b = copy.deepcopy(TWIN["readings"])
    shift = tick - b["tick"]
    b["tick"], b["time"] = tick, _shift(b["time"], shift)
    for r in b["readings"]:
        r["tick"] = tick
        r["timestamp"] = _shift(r["timestamp"], shift)
        r["reading_id"] = f"rd{tick:07d}-" + r["reading_id"].split("-", 1)[1]
        key = r["device_id"] + (f"#{r['channel']}" if r["channel"] else "")
        if key in changes:
            r["value"] = changes[key]
    return b


def errors(brain_bus):
    return brain_bus.on("brain/error")


# --- mapping ------------------------------------------------------------------------------

def test_ids_are_brain_ids():
    assert brain_id("TRF-01") == "trf-01"
    assert brain_id("AIR-01.pm25") == "air-01-pm25"
    assert brain_id("north_hills") == "north-hills"


def test_meta_covers_the_real_city():
    m = CityMap.build(TWIN["nodes"], TWIN["actions"], CFG)
    meta = m.meta()
    assert {z["zone_id"] for z in meta["zones"]} == {"port", "industrial", "centre", "old-town", "north-hills", "university"}
    assert all(z["adjacent"] for z in meta["zones"])                      # every zone touches another
    assert {s["type"] for s in meta["sensors"]} >= {"water_level", "traffic_speed", "traffic_density", "power_load", "air_quality"}
    ids = {a["actuator_id"]: a for a in meta["actuators"]}
    assert ids["trf-01-signal"]["actions"] == ["normal", "priority"]
    assert ids["wat-01-valve"]["type"] == "valve" and ids["sh-03-grid"]["type"] == "power_grid"
    assert {u["type"] for u in meta["units"]} == {"ambulance", "fire_truck", "police"}
    assert "trf-01-avg-speed" in ids["trf-01-signal"]["near"]                # own site, for the effect check
    assert not any(s.startswith("trf-07") for s in ids["trf-01-signal"]["near"])
    assert all(u["home_zone"] == "centre" for u in meta["units"])          # EMG-05 is in the centre


def test_commands_become_twin_actions():
    m = CityMap.build(TWIN["nodes"], TWIN["actions"], CFG)
    r = m.command({"target_id": "trf-01-signal", "action": "priority"})
    assert (r.action, r.targets, r.params, r.preview_required) == ("set_signal_plan", ["TRF-01"], {"plan": "favor_main_road"}, False)
    r = m.command({"target_id": "wat-01-valve", "action": "open", "parameters": {"opening": 0.5}})
    assert (r.action, r.params, r.preview_required) == ("set_valve_position", {"position": 50.0}, True)
    r = m.command({"target_id": "pwr-01-grid", "action": "shed"})
    assert r.params == {"state": "open"}
    r = m.command({"target_id": "unit-fire-truck-01", "action": "dispatch", "parameters": {"zone_id": "port"}})
    assert (r.action, r.targets, r.params) == ("dispatch", ["EMG-05"], {"unit_type": "fire", "destination": "SH-01", "units": 1})
    with pytest.raises(CommandError):
        m.command({"target_id": "trf-01-signal", "action": "open"})
    with pytest.raises(CommandError):
        m.command({"target_id": "wat-01-valve", "action": "open", "parameters": {"opening": 3}})


# --- Twin -> Brain, checked by the Brain's input module -----------------------------------

def test_meta_and_readings_pass_the_brain_input_checks(wire):
    bridge, bus, brain_bus, flush = wire
    load(bridge)
    flush()
    sent = bridge.relay_batch(batch(16))
    assert sent == len(bridge.map.sensors)                                  # one reading per relayed sensor
    flush()
    assert errors(brain_bus) == []
    readings = brain_bus.on("brain/internal/reading")
    assert len(readings) == sent
    water = next(r for r in readings if r["sensor_id"] == "wat-01-water-level")
    assert water["unit"] == "m" and 0.3 < water["value"] < 0.5               # cm -> m


def test_same_tick_is_not_sent_twice_and_next_tick_passes(wire):
    bridge, bus, brain_bus, flush = wire
    load(bridge)
    bridge.relay_batch(batch(16))
    assert bridge.relay_batch(batch(16)) == 0
    bridge.relay_batch(batch(17))
    flush()
    assert errors(brain_bus) == []                                          # seq rises, ids unique


def test_twin_restart_resets_the_brain_seq(wire):
    bridge, bus, brain_bus, flush = wire
    load(bridge)
    bridge.relay_batch(batch(50))
    flush()
    bridge.relay_batch(batch(3))                                            # tick went back: the Twin restarted
    flush()
    assert [e for e in errors(brain_bus) if e["code"] == "E_REPLAY"] == []


def test_out_of_range_value_is_held_back(wire):
    bridge, bus, brain_bus, flush = wire
    load(bridge)
    bridge.relay_batch(batch(16, **{"WAT-01.water_level": 5000.0}))         # 50 m: outside the Brain's 0..10
    flush()
    assert errors(brain_bus) == [] and bridge.stats["skipped"] == 1


def test_call_rate_becomes_one_call_then_waits(wire, clock):
    bridge, bus, brain_bus, flush = wire
    load(bridge)
    bridge.relay_batch(batch(16, **{"EMG-01.emergency_calls#fire": 3.0}))
    bridge.relay_batch(batch(17, **{"EMG-01.emergency_calls#fire": 3.0}))  # same second: no second call
    flush()
    calls = brain_bus.on("brain/internal/call")
    assert len(calls) == 1 and calls[0]["category"] == "fire" and calls[0]["zone_id"] == "old-town"
    assert errors(brain_bus) == []


def test_timestamps_are_fresh_although_the_twin_clock_is_simulated(wire):
    bridge, bus, brain_bus, flush = wire
    load(bridge)
    assert TWIN["readings"]["readings"][0]["timestamp"].startswith("2026-10-05")
    bridge.relay_batch(batch(16))
    flush()
    assert [e for e in errors(brain_bus) if e["code"] == "E_STALE"] == []


def test_sealed_for_the_guardian_too(tmp_path, clock):
    bus = Bus()
    bridge = BridgeService(bus, key=KEY, guardian_key=GKEY, cfg=copy.deepcopy(CFG), clock=clock,
                           logger=EventLogger(f"tbg-{id(tmp_path)}"))
    load(bridge)
    env = json.loads(bus.sent[0][1])
    assert set(env["hmacs"]) == {"brain", "guardian"}


# --- Brain -> Twin --------------------------------------------------------------------------

class FakeTwin:
    def __init__(self, actuate_status="committed", preview_ok=True, fail=None):
        self.calls: list[tuple[str, dict]] = []
        self.actuate_status, self.preview_ok, self.fail = actuate_status, preview_ok, fail

    async def __call__(self, tool, args):
        self.calls.append((tool, args))
        if self.fail and tool == self.fail[0]:
            raise TwinCallError(f"{tool}: boom", self.fail[1])
        if tool == "get_clock":
            return TWIN["clock"]
        if tool == "preview_action":
            return {"would_pass_checks": self.preview_ok, "blocked_by": [] if self.preview_ok else ["CAP_EXCEEDED"]}
        if tool == "actuate":
            return {"status": self.actuate_status, "action_id": "act-1", "code": None if self.actuate_status == "committed" else "TOKEN_INVALID"}
        raise AssertionError(tool)


def command(clock, target, action, parameters=None, key=KEY, cid="brain-000042"):
    body = {"id": cid, "timestamp": clock.iso(), "source": "brain", "correlation_id": "tw-1",
            "target_id": target, "action": action, "parameters": parameters or {}}
    return f"brain/cmd/{target}", seal_multi(body, {"twin": key, "guardian": GKEY})


def run_cmd(bridge, clock, twin, *args, **kw):
    job = bridge.handle(*command(clock, *args, **kw))
    if job is not None:
        asyncio.run(bridge.execute(twin, *job))
    return job


def test_valve_command_previews_tokens_actuates_and_acks(wire, clock):
    bridge, bus, brain_bus, flush = wire
    load(bridge)
    flush()
    twin = FakeTwin()
    run_cmd(bridge, clock, twin, "wat-01-valve", "open", {"opening": 1.0})
    assert [c[0] for c in twin.calls] == ["preview_action", "get_clock", "actuate"]
    act = twin.calls[-1][1]
    assert act["idempotency_key"] == "brain-000042" and act["targets"] == ["WAT-01"] and act["params"] == {"position": 100.0}
    assert act["token"].endswith(".")                                       # unsigned stand-in
    flush()
    acks = brain_bus.on("brain/internal/ack")
    assert errors(brain_bus) == [] and acks and acks[-1]["result"] == "done"


def test_signal_needs_no_preview(wire, clock):
    bridge, *_ = wire
    load(bridge)
    twin = FakeTwin()
    run_cmd(bridge, clock, twin, "trf-01-signal", "priority")
    assert [c[0] for c in twin.calls] == ["get_clock", "actuate"]


def test_twin_refusal_is_acked_rejected(wire, clock):
    bridge, bus, brain_bus, flush = wire
    load(bridge)
    flush()
    run_cmd(bridge, clock, FakeTwin(actuate_status="rejected"), "trf-01-signal", "priority")
    flush()
    acks = brain_bus.on("brain/internal/ack")
    assert acks[-1]["result"] == "rejected" and errors(brain_bus) == []


def test_preview_block_stops_before_actuate(wire, clock):
    bridge, *_ = wire
    load(bridge)
    twin = FakeTwin(preview_ok=False)
    run_cmd(bridge, clock, twin, "wat-01-valve", "open", {"opening": 1.0})
    assert [c[0] for c in twin.calls] == ["preview_action"]


def test_twin_unreachable_is_acked_failed(wire, clock):
    bridge, bus, *_ = wire
    load(bridge)
    bus.clear()
    run_cmd(bridge, clock, FakeTwin(fail=("actuate", None)), "trf-01-signal", "priority")
    body = json.loads(json.loads(bus.sent[-1][1])["body"])
    assert body["result"] == "failed"


def test_dispatch_then_unit_busy_then_free(wire, clock):
    bridge, bus, brain_bus, flush = wire
    load(bridge)
    flush()
    twin = FakeTwin()
    run_cmd(bridge, clock, twin, "unit-ambulance-01", "dispatch", {"zone_id": "port"})
    assert twin.calls[-1][1]["params"] == {"unit_type": "ambulance", "destination": "SH-01", "units": 1}
    assert run_cmd(bridge, clock, twin, "unit-ambulance-01", "dispatch", {"zone_id": "port"}, cid="brain-000043") is None
    flush()
    assert errors(brain_bus) == []
    acks = [a for a in brain_bus.on("brain/internal/ack") if a.get("correlation_id", "").startswith("brain-")]
    assert [a["result"] for a in acks] == ["done", "rejected"]               # second one: unit_busy
    clock.t += CFG["units"]["busy_s"] + 1
    bridge.relay_batch(batch(99))
    states = [json.loads(json.loads(p)["body"]) for t, p, *_ in bus.sent if t == "twin/unit/unit-ambulance-01"]
    assert states and states[-1]["status"] == "free"
    flush()
    assert errors(brain_bus) == []


def test_bad_hmac_and_stale_commands_are_refused(wire, clock):
    bridge, *_ = wire
    load(bridge)
    assert bridge.handle(*command(clock, "trf-01-signal", "priority", key=b"wrong")) is None
    topic, payload = command(clock, "trf-01-signal", "priority")
    clock.t += 60
    assert bridge.handle(topic, payload) is None
    assert bridge.stats["refused"] == 2


def test_launcher_real_twin_replaces_the_mock_twin():
    import importlib.util
    from argparse import Namespace
    spec = importlib.util.spec_from_file_location("brain_launcher_tb", Path(config.BRAIN_ROOT) / "run.py")
    run = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run)
    cfg = config.load("launch")
    mods = run.select(Namespace(mock_llm=True, mocks="all", only=None, without=None, real_twin=True), cfg)
    assert "twin" not in mods and mods["twin-bridge"] == "src.twin_bridge" and "guardian" in mods


# --- commands_only mode: another publisher owns the city ------------------------------------

@pytest.fixture
def cmd_only(tmp_path, clock):
    cfg = copy.deepcopy(CFG)
    cfg["mode"] = "commands_only"
    bus = Bus()
    bridge = BridgeService(bus, key=KEY, cfg=cfg, clock=clock,
                           logger=EventLogger(f"tbc-{id(tmp_path)}", str(tmp_path / "tbc.jsonl")))
    return bridge, bus


def test_commands_only_publishes_no_city_readings_or_status(cmd_only):
    bridge, bus = cmd_only
    load(bridge)
    assert bridge.online and bridge.map is not None                    # still reads the Twin's city
    assert bridge.relay_batch(batch(16, **{"EMG-01.emergency_calls#fire": 3.0})) == 0
    bridge.set_offline("test")
    assert bus.sent == []                                               # no meta, reading, call or status


def test_commands_only_still_carries_commands_and_acks(cmd_only, clock):
    bridge, bus = cmd_only
    load(bridge)
    twin = FakeTwin()
    run_cmd(bridge, clock, twin, "trf-01-signal", "priority")
    assert [c[0] for c in twin.calls] == ["get_clock", "actuate"]
    assert [t for t, *_ in bus.sent] == ["twin/actuator/trf-01-signal"]
    body = json.loads(json.loads(bus.sent[0][1])["body"])
    assert body["result"] == "done" and body["correlation_id"] == "brain-000042"


def test_unknown_mode_is_refused(clock):
    cfg = copy.deepcopy(CFG)
    cfg["mode"] = "readings_only"
    with pytest.raises(ValueError):
        BridgeService(Bus(), key=KEY, cfg=cfg, clock=clock)


# --- publish_city / publish_readings ----------------------------------------------------------

def make_bridge(tmp_path, clock, **cfg_over):
    cfg = copy.deepcopy(CFG)
    cfg.update(cfg_over)
    bus = Bus()
    return BridgeService(bus, key=KEY, cfg=cfg, clock=clock,
                         logger=EventLogger(f"tbp-{id(tmp_path)}-{len(cfg_over)}")), bus


def test_city_on_readings_off(tmp_path, clock):
    """The Twin team's link sends readings; the bridge keeps twin/meta (the actuator and unit ids)."""
    bridge, bus = make_bridge(tmp_path, clock, publish_city=True, publish_readings=False)
    load(bridge)
    bridge.relay_batch(batch(16))
    topics = [t for t, *_ in bus.sent]
    assert "twin/meta" in topics
    assert not [t for t in topics if t.startswith("city/") or t == "twin/status"]
    meta = json.loads(json.loads(next(p for t, p, *_ in bus.sent if t == "twin/meta"))["body"])
    assert meta["actuators"] and meta["units"]


def test_readings_on_city_off(tmp_path, clock):
    bridge, bus = make_bridge(tmp_path, clock, publish_city=False, publish_readings=True)
    load(bridge)
    bridge.relay_batch(batch(16))
    topics = [t for t, *_ in bus.sent]
    assert "twin/meta" not in topics and "twin/status" in topics
    assert any(t.startswith("city/") for t in topics)


def test_explicit_setting_wins_over_mode(tmp_path, clock):
    bridge, _ = make_bridge(tmp_path, clock, mode="commands_only", publish_city="true")
    assert bridge.publishes_city and not bridge.publishes_readings


def test_calls_follow_readings_by_default(tmp_path, clock):
    bridge, _ = make_bridge(tmp_path, clock, publish_readings=False)
    assert not bridge.publishes_calls
    bridge, _ = make_bridge(tmp_path, clock)
    assert bridge.publishes_calls


def test_calls_on_readings_off(tmp_path, clock):
    """The Twin team's link sends readings but no calls: the bridge keeps the calls (and the city)."""
    bridge, bus = make_bridge(tmp_path, clock, publish_city=True, publish_readings=False, publish_calls=True)
    load(bridge)
    bridge.relay_batch(batch(16, **{"EMG-01.emergency_calls#fire": 3.0}))
    topics = [t for t, *_ in bus.sent]
    assert [t for t in topics if t.startswith("city/") and t.endswith("/call")] == ["city/old-town/call"]
    assert not [t for t in topics if "/sensor/" in t or t == "twin/status"]
    assert "twin/meta" in topics


def test_calls_only_pass_the_brain_input_checks(tmp_path, clock):
    """A call from a bridge that sends no readings and no twin/status is still accepted by the Brain."""
    bus, brain_bus = Bus(), Bus()
    brain = InputService(brain_bus, hmac_keys={"twin": KEY, "guardian": GKEY}, clock=clock,
                         logger=EventLogger(f"in-c-{id(tmp_path)}", str(tmp_path / "in.jsonl")))
    cfg = copy.deepcopy(CFG)
    cfg.update(publish_city=True, publish_readings=False, publish_calls=True)
    bridge = BridgeService(bus, key=KEY, cfg=cfg, clock=clock, logger=EventLogger(f"tb-c-{id(tmp_path)}"))
    load(bridge)
    bridge.relay_batch(batch(16, **{"EMG-01.emergency_calls#fire": 3.0}))
    for topic, payload, _, _ in bus.sent:
        brain.handle(topic, payload, False)
    calls = brain_bus.on("brain/internal/call")
    assert len(calls) == 1 and calls[0]["zone_id"] == "old-town" and calls[0]["category"] == "fire"
    assert errors(brain_bus) == []


def test_calls_off_readings_on(tmp_path, clock):
    bridge, bus = make_bridge(tmp_path, clock, publish_calls=False)
    load(bridge)
    bridge.relay_batch(batch(16, **{"EMG-01.emergency_calls#fire": 3.0}))
    topics = [t for t, *_ in bus.sent]
    assert any("/sensor/" in t for t in topics)
    assert not [t for t in topics if t.endswith("/call")]


# --- ids and ages kept (no re-stamping) ---------------------------------------------------------

def test_reading_keeps_the_twin_id_and_tick(wire):
    bridge, bus, brain_bus, flush = wire
    load(bridge)
    bus.clear()
    bridge.relay_batch(batch(16))
    body = json.loads(json.loads(next(p for t, p, *_ in bus.sent if t.startswith("city/")))["body"])
    assert body["id"].startswith("rd0000016-") and body["seq"] == 16


def test_replayed_reading_reaches_the_brain_old_and_is_refused(wire, clock):
    """replay_exact: the Twin re-sends a reading 30 ticks old (same id, old tick and time) among fresh ones.
    The bridge keeps its age, so the Brain's own input refuses it; every other reading is accepted."""
    bridge, bus, brain_bus, flush = wire
    load(bridge)
    flush()
    for tick in range(16, 47):                                         # 31 s of normal readings, live
        clock.t += 1
        bridge.relay_batch(batch(tick))
        flush()
    assert errors(brain_bus) == []
    clock.t += 1
    b = batch(47)
    old = batch(17)                                                    # the reading the attacker replays
    i = next(k for k, r in enumerate(b["readings"]) if r["device_id"] == "PWR-03.load_kw")
    b["readings"][i] = next(r for r in old["readings"] if r["device_id"] == "PWR-03.load_kw")
    bridge.relay_batch(b)
    flush()
    errs = errors(brain_bus)
    assert len(errs) == 1 and errs[0]["code"] in ("E_STALE", "E_REPLAY") and "pwr-03-load-kw" in errs[0]["topic"]


def test_relay_mode_hides_the_replay(tmp_path, clock):
    """The old behaviour, kept only as an option: every reading stamped now, the replay looks fresh."""
    bridge, bus = make_bridge(tmp_path, clock, timestamps="relay")
    load(bridge)
    b = batch(47)
    b["readings"][0]["timestamp"] = _shift(b["readings"][0]["timestamp"], -30)
    bridge.relay_batch(b)
    body = json.loads(json.loads(next(p for t, p, *_ in bus.sent if t.startswith("city/")))["body"])
    assert abs(datetime.fromisoformat(body["timestamp"].replace("Z", "+00:00")).timestamp() - clock.t) < 1
