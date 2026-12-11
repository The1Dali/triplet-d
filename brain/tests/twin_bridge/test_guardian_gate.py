"""Guardian gate (src/twin_bridge/gate.py): the bridge asks the real Guardian (POST /v1/actuator-calls) first.

The Guardian here is a fake with the real contract (guardian/INTERFACE.md 4.3): verdicts by sensor id, a decision
`forwarded` or `blocked` with reasons, `approved` for the "the Brain carries it out" answer agreed with the
Guardian team, 422 for a request its schema refuses (today's main: Brain action names are not in its list yet).
"""

from __future__ import annotations

import asyncio
import copy
import json

import pytest

from src.common.envelope import seal_multi
from src.common.log import EventLogger
from src.twin_bridge.gate import GuardianUnreachable
from src.twin_bridge.service import BridgeService
from tests.input.conftest import Bus, Clock
from tests.twin_bridge.test_bridge import CFG, GKEY, KEY, FakeTwin, load


class FakeGuardian:
    def __init__(self, decision="approved", reasons=(), status=200, verdicts=None, down=False, reply=None, zones=None):
        self.decision, self.reasons, self.status, self.down = decision, list(reasons), status, down
        self.verdicts = verdicts if verdicts is not None else {}       # guardian sensor id -> status
        self.zones = zones or {}                                       # guardian sensor id -> its zone
        self.reply = reply or {"status": "ok", "current_state": {}, "reverts_at": None}
        self.posts: list[tuple[str, dict]] = []

    async def __call__(self, path, body):
        self.posts.append((path, body))
        if self.down:
            raise GuardianUnreachable("ConnectError")
        if path == "/v1/verdicts/request":
            st = self.verdicts.get(body["sensor_id"], "trusted")
            out = {"verdict_id": f"verdict-{body['sensor_id']}", "sensor_id": body["sensor_id"], "status": st}
            return 200, {**out, "zone_id": self.zones[body["sensor_id"]]} if body["sensor_id"] in self.zones else out
        if path == "/v1/actuator-calls":
            if self.status != 200:
                return self.status, {"detail": [{"loc": ["body", "action"], "msg": "Input should be 'set_valve_state'"}]}
            out = {"call_id": body["call_id"], "decision": self.decision, "reasons": self.reasons}
            if self.decision == "forwarded":
                out["twin_reply"] = self.reply
            return 200, out
        raise AssertionError(path)

    def call(self):
        return next(b for p, b in self.posts if p == "/v1/actuator-calls")


@pytest.fixture
def gated(tmp_path):
    clock, bus = Clock(), Bus()
    cfg = copy.deepcopy(CFG)
    cfg["guardian_gate"]["enabled"] = True
    bridge = BridgeService(bus, key=KEY, cfg=cfg, clock=clock, logger=EventLogger(f"tbgate-{id(tmp_path)}"))
    load(bridge)
    bus.clear()
    return bridge, bus, clock


def send(bridge, clock, guardian, twin, target, action, parameters=None, **extra):
    body = {"id": "brain-000042", "timestamp": clock.iso(), "source": "brain", "correlation_id": "tw-1",
            "target_id": target, "action": action, "parameters": parameters or {}, **extra}
    bridge.guardian_post = guardian
    job = bridge.handle(f"brain/cmd/{target}", seal_multi(body, {"twin": KEY, "guardian": GKEY}))
    assert job is not None
    asyncio.run(bridge.execute(twin, *job))


def acks(bus):
    out = []
    for topic, payload, _, _ in bus.sent:
        if topic.startswith(("twin/actuator/", "twin/unit/")):
            env = json.loads(payload)
            out.append(json.loads(env["body"]))
    return out


def test_off_by_default():
    bridge = BridgeService(Bus(), key=KEY, cfg=copy.deepcopy(CFG), clock=Clock(), logger=EventLogger("tbgate-off"))
    assert bridge.gate is None


def test_approved_is_carried_out_by_the_bridge(gated):
    bridge, bus, clock = gated
    g, twin = FakeGuardian("approved"), FakeTwin()
    send(bridge, clock, g, twin, "trf-06-signal", "priority", incident_id="inc-0001",
         trust_sensors=["trf-06-avg-speed"])
    call = g.call()
    assert call == {"call_id": "brain-000042", "actuator_id": "trf-06-signal", "action": "priority", "params": {},
                    "zone_id": "zone-dip-2-3", "requesting_layer": "brain", "trust_ref": "verdict-cam-trf-06",
                    "justification": "priority trf-06-signal for inc-0001", "incident_id": "inc-0001"}
    assert [c[0] for c in twin.calls] == ["get_clock", "actuate"]
    assert acks(bus)[-1]["result"] == "done"


def test_blocked_never_reaches_the_twin(gated):
    bridge, bus, clock = gated
    g, twin = FakeGuardian("blocked", ["trust_ref_not_trusted", "sensor_isolated"]), FakeTwin()
    send(bridge, clock, g, twin, "sh-05-signal", "priority", trust_sensors=["sh-05-avg-speed"])
    assert twin.calls == []
    ack = acks(bus)[-1]
    assert ack["result"] == "rejected" and ack["reason"] == "guardian_blocked: trust_ref_not_trusted, sensor_isolated"


def test_forwarded_is_acked_from_the_guardian_reply_without_calling_the_twin_again(gated):
    bridge, bus, clock = gated
    g, twin = FakeGuardian("forwarded"), FakeTwin()
    send(bridge, clock, g, twin, "trf-06-signal", "priority")
    assert twin.calls == [] and acks(bus)[-1]["result"] == "done"


def test_forwarded_but_refused_by_the_twin(gated):
    bridge, bus, clock = gated
    g = FakeGuardian("forwarded", ["twin_rejected"], reply={"status": "rejected"})
    send(bridge, clock, g, FakeTwin(), "trf-06-signal", "priority")
    assert acks(bus)[-1]["result"] == "rejected"


def test_a_request_the_guardian_refuses_is_blocked(gated):
    """Today's Guardian main: `priority` is not in its action list -> 422 -> nothing is sent."""
    bridge, bus, clock = gated
    g, twin = FakeGuardian(status=422), FakeTwin()
    send(bridge, clock, g, twin, "trf-06-signal", "priority")
    assert twin.calls == []
    ack = acks(bus)[-1]
    assert ack["result"] == "rejected" and "guardian_http_422" in ack["reason"] and "action" in ack["reason"]


def test_guardian_unreachable_fails_closed(gated):
    bridge, bus, clock = gated
    twin = FakeTwin()
    send(bridge, clock, FakeGuardian(down=True), twin, "trf-06-signal", "priority")
    assert twin.calls == [] and "guardian_unreachable" in acks(bus)[-1]["reason"]


def test_no_guardian_connection_fails_closed(gated):
    bridge, bus, clock = gated
    twin = FakeTwin()
    send(bridge, clock, None, twin, "trf-06-signal", "priority")
    assert twin.calls == [] and acks(bus)[-1]["result"] == "rejected"


def test_trust_ref_is_the_sensor_that_checks_the_target(gated):
    """The Guardian accepts only the verdict of the target's own checking sensor: the gate asks for that one only,
    whatever other sensors stood behind the decision."""
    bridge, bus, clock = gated
    g = FakeGuardian("approved", verdicts={"cam-sh-05": "untrusted"})
    send(bridge, clock, g, FakeTwin(), "trf-06-signal", "priority", trust_sensors=["sh-05-avg-speed", "trf-06-avg-speed"])
    asked = [b["sensor_id"] for p, b in g.posts if p == "/v1/verdicts/request"]
    assert asked == ["cam-trf-06"] and g.call()["trust_ref"] == "verdict-cam-trf-06"


def test_a_valve_is_checked_by_its_flow_meter(gated):
    bridge, bus, clock = gated
    g = FakeGuardian("approved")
    send(bridge, clock, g, FakeTwin(), "wat-01-valve", "close", trust_sensors=["wat-01-water-level"])
    assert g.call()["trust_ref"] == "verdict-fm-wat-01"


def test_with_no_trusted_sensor_the_guardian_still_decides(gated):
    bridge, bus, clock = gated
    g = FakeGuardian("blocked", ["trust_ref_not_trusted"], verdicts={"cam-sh-05": "untrusted"})
    send(bridge, clock, g, FakeTwin(), "sh-05-signal", "priority", trust_sensors=["sh-05-avg-speed"])
    assert g.call()["trust_ref"] == "verdict-cam-sh-05"           # the gate never decides by itself


def test_a_unit_dispatch_names_the_incident_zone(gated):
    bridge, bus, clock = gated
    g = FakeGuardian("approved")
    send(bridge, clock, g, FakeTwin(), "unit-police-01", "dispatch", {"zone_id": "north-hills"},
         incident_id="inc-0002", trust_sensors=["trf-02-avg-speed"])
    call = g.call()
    assert call["zone_id"] == "zone-dip-1-4" and call["params"] == {"zone_id": "zone-dip-1-4"}   # Guardian's names
    assert call["trust_ref"] == "verdict-cam-trf-02" and call["incident_id"] == "inc-0002"


def test_a_unit_prefers_a_trusted_sensor_in_its_destination_zone(gated):
    bridge, bus, clock = gated
    g = FakeGuardian("approved", zones={"cam-sh-05": "zone-03", "cam-trf-02": "zone-dip-1-4"})
    send(bridge, clock, g, FakeTwin(), "unit-police-01", "dispatch", {"zone_id": "north-hills"},
         incident_id="inc-0002", trust_sensors=["sh-05-avg-speed", "trf-02-avg-speed"])
    assert g.call()["trust_ref"] == "verdict-cam-trf-02"
