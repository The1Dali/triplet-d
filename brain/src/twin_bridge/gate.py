"""Guardian gate: the bridge asks the real Guardian before it carries out a Brain command.

    Brain --brain/cmd--> bridge --POST /v1/actuator-calls--> Guardian (call auditor)
                                 <-- approved | forwarded | blocked (+ reasons) --
    approved   the Guardian allows it and leaves it to the bridge: preview, token and actuate as without the gate
    forwarded  the Guardian carried it out itself: the bridge acks from the Guardian's twin_reply, the Twin is not
               called a second time
    blocked    nothing reaches the Twin: the bridge acks `rejected` with the Guardian's reasons

The command names stay the Brain's (`trf-06-signal`, `priority`): the Guardian's Twin-name adapter translates them
(guardian/config/twin_names.yaml mirrors this bridge's `actuators`). `trust_ref` is a fresh verdict id: the bridge
asks the Guardian for one (POST /v1/verdicts/request). For a signal, valve or grid it is the sensor the Guardian
checks that target with (`check_sensors`: trf-06-signal -> cam-trf-06), nothing else: the Guardian refuses a verdict
on another sensor. For a unit it is the sensors the Brain named behind the decision (`trust_sensors`), a trusted one
in the destination zone first. The Guardian judges it; the bridge never skips the call because a verdict looks bad.
Zones are the Guardian's names, also the unit's `params.zone_id` in the call (the command itself keeps the Brain's).

The gate fails closed: the Guardian unreachable, a refused request (401, 422) or an answer that is not understood
is `blocked`. Nothing here knows HTTP: the bridge gives an async `post(path, body) -> (status, body)`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .mapping import CityMap

Post = Callable[[str, dict[str, Any]], Awaitable[tuple[int, Any]]]


class GuardianUnreachable(Exception):
    """The Guardian did not answer (connection refused, timeout)."""


@dataclass
class GateAnswer:
    decision: str                       # approved | forwarded | blocked
    reasons: list[str] = field(default_factory=list)
    twin_reply: dict[str, Any] | None = None
    trust_ref: str | None = None
    call: dict[str, Any] | None = None


class GuardianGate:
    def __init__(self, cfg: dict[str, Any], guardian_cfg: dict[str, Any]):
        self.max_lookups = int(cfg.get("max_trust_lookups", 3))
        self.approve = set(cfg.get("approve_decisions", ["approved"]))
        self.forward = set(cfg.get("forward_decisions", ["forwarded"]))
        # Twin sensor name -> the Guardian's id prefix (cam, wl, fm), from config/guardian-bridge.yaml
        self.prefix = {name: p for p, names in (guardian_cfg.get("sensors") or {}).items() for name in names}
        # Brain zone -> the Guardian's zone (the relay's name)
        self.zone = {b: g for g, b in (guardian_cfg.get("zones") or {}).items()}
        # actuator suffix (signal, valve, grid) -> prefix of the Guardian sensor that checks it at the same node
        self.check = {str(k): str(v) for k, v in (cfg.get("check_sensors") or {}).items()}

    # --- names ----------------------------------------------------------------------------

    def guardian_sensor(self, city: CityMap, brain_sensor: str) -> str | None:
        """A Brain sensor id (trf-06-avg-speed) -> the Guardian's id (cam-trf-06), or None if it has none."""
        for device, route in city.sensors.items():
            if route.sensor_id == brain_sensor:
                node, _, name = device.partition(".")
                p = self.prefix.get(name)
                return f"{p}-{node.lower()}" if p else None
        return None

    def node_sensors(self, city: CityMap, target: str) -> list[str]:
        """The Guardian sensors at the node that carries an actuator (none for a unit)."""
        route = city.actuators.get(target)
        if route is None:
            return []
        out = []
        for device in city.sensors:
            node, _, name = device.partition(".")
            if node == route.node_id and name in self.prefix:
                gid = f"{self.prefix[name]}-{node.lower()}"
                if gid not in out:
                    out.append(gid)
        return out

    def check_sensor(self, city: CityMap, target: str) -> str | None:
        """The Guardian sensor that checks an actuator (trf-06-signal -> cam-trf-06), or None (units, no prefix)."""
        route = city.actuators.get(target)
        prefix = self.check.get(target.rsplit("-", 1)[-1]) if route else None
        return f"{prefix}-{route.node_id.lower()}" if route and prefix else None

    def target_zone(self, city: CityMap, cmd: dict[str, Any]) -> str | None:
        target = cmd.get("target_id")
        if target in city.actuators:
            brain_zone = city.actuators[target].zone_id
        else:
            brain_zone = (cmd.get("parameters") or {}).get("zone_id") or getattr(city.units.get(target), "home_zone", None)
        return self.zone.get(brain_zone) if brain_zone else None

    # --- the two calls --------------------------------------------------------------------

    async def trust_ref(self, post: Post, city: CityMap, cmd: dict[str, Any]) -> str | None:
        """The checking sensor's verdict id; else the first trusted one among the candidates (in the target's zone
        first); else the first verdict id at all; else None."""
        own = self.check_sensor(city, str(cmd.get("target_id")))
        if own:
            status, body = await post("/v1/verdicts/request", {"sensor_id": own})
            ok = status == 200 and isinstance(body, dict) and body.get("verdict_id")
            return str(body["verdict_id"]) if ok else None
        zone = self.target_zone(city, cmd)
        candidates: list[str] = []
        for sid in cmd.get("trust_sensors") or []:
            gid = self.guardian_sensor(city, str(sid))
            if gid and gid not in candidates:
                candidates.append(gid)
        for gid in self.node_sensors(city, str(cmd.get("target_id"))):
            if gid not in candidates:
                candidates.append(gid)
        first: str | None = None
        trusted: str | None = None
        for gid in candidates[: self.max_lookups]:
            status, body = await post("/v1/verdicts/request", {"sensor_id": gid})
            if status != 200 or not isinstance(body, dict) or not body.get("verdict_id"):
                continue
            if body.get("status") == "trusted":
                if not zone or body.get("zone_id") in (None, zone):
                    return str(body["verdict_id"])
                trusted = trusted or str(body["verdict_id"])
            first = first or str(body["verdict_id"])
        return trusted or first

    def call(self, city: CityMap, cmd: dict[str, Any], trust_ref: str | None) -> dict[str, Any]:
        target, action = str(cmd.get("target_id")), str(cmd.get("action"))
        incident = cmd.get("incident_id")
        zone = self.target_zone(city, cmd)
        params = dict(cmd.get("parameters") or {})
        if "zone_id" in params and target not in city.actuators:      # a unit: the destination in the Guardian's name
            params["zone_id"] = zone or params["zone_id"]
        body: dict[str, Any] = {
            "call_id": str(cmd["id"]), "actuator_id": target, "action": action,
            "params": params, "zone_id": zone,
            "requesting_layer": "brain", "trust_ref": trust_ref,
            "justification": f"{action} {target}" + (f" for {incident}" if incident else ""),
            "incident_id": incident,
        }
        return {k: v for k, v in body.items() if v is not None}

    async def ask(self, post: Post, city: CityMap, cmd: dict[str, Any]) -> GateAnswer:
        try:
            ref = await self.trust_ref(post, city, cmd)
            call = self.call(city, cmd, ref)
            status, body = await post("/v1/actuator-calls", call)
        except GuardianUnreachable as e:
            return GateAnswer("blocked", ["guardian_unreachable", str(e)[:120]])
        return self.answer(status, body, ref, call)

    def answer(self, status: int, body: Any, ref: str | None, call: dict[str, Any]) -> GateAnswer:
        if status != 200 or not isinstance(body, dict):
            code = body.get("error") if isinstance(body, dict) else None
            if code is None and isinstance(body, dict) and isinstance(body.get("detail"), list):
                code = "invalid_request: " + "; ".join(
                    f"{'.'.join(str(x) for x in d.get('loc', [])[1:])} {d.get('msg', '')}".strip()
                    for d in body["detail"][:3] if isinstance(d, dict))
            return GateAnswer("blocked", [f"guardian_http_{status}", str(code or "no details")[:200]], None, ref, call)
        decision = str(body.get("decision"))
        reasons = [str(r) for r in body.get("reasons") or []]
        reply = body.get("twin_reply") if isinstance(body.get("twin_reply"), dict) else None
        if decision in self.approve:
            return GateAnswer("approved", reasons, None, ref, call)
        if decision in self.forward:
            return GateAnswer("forwarded", reasons, reply, ref, call)
        if decision == "blocked":
            return GateAnswer("blocked", reasons or ["blocked"], None, ref, call)
        return GateAnswer("blocked", [f"unknown_decision {decision!r}"], None, ref, call)
