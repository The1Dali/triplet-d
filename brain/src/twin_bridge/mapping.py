"""Translation between the real Twin's MCP data and the Brain's MQTT messages. Pure: no network, no clock.

Built once from the Twin's `list_nodes` + `list_actions` answers and config/twin-bridge.yaml:

    m = CityMap.build(nodes, actions, cfg)
    m.meta()                      # body of twin/meta (zones, sensors, actuators, units)
    m.reading(twin_reading)       # -> Relay(sensor_id, zone_id, type, value, unit) or None
    m.call_rate(twin_reading)     # -> (node, zone_id, category, rate) for emergency_calls, else None
    m.command(brain_cmd)          # -> TwinRequest(action, targets, params) or raises CommandError

Id rules: Brain ids are [a-z0-9-]+. TRF-01 -> trf-01; sensor TRF-01.avg_speed -> trf-01-avg-speed;
actuator <node>-<suffix> (trf-01-signal); units <type>-NN at the dispatch centre (unit-ambulance-01).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


class CommandError(Exception):
    """A Brain command the bridge cannot turn into a Twin action. `reason` goes into the ack."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def brain_id(text: str) -> str:
    """Any Twin name -> a Brain id: lowercase, every run of other characters becomes one dash."""
    out = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if not out:
        raise ValueError(f"cannot make a Brain id from {text!r}")
    return out


@dataclass(frozen=True, slots=True)
class SensorRoute:
    sensor_id: str
    zone_id: str
    type: str
    unit: str
    scale: float
    min: float
    max: float
    alert: float | None


@dataclass(frozen=True, slots=True)
class ActuatorRoute:
    actuator_id: str
    node_id: str               # the Twin node that carries the action
    twin_action: str
    type: str
    zone_id: str
    actions: dict[str, dict[str, Any]]   # Brain action -> Twin params (templates)


@dataclass(frozen=True, slots=True)
class UnitRoute:
    unit_id: str
    type: str                  # Brain unit type (ambulance, fire_truck, police)
    twin_type: str             # Twin unit_type (ambulance, fire, police)
    centre: str                # Twin node of the dispatch centre
    home_zone: str


@dataclass(frozen=True, slots=True)
class Relay:
    sensor_id: str
    zone_id: str
    type: str
    value: float
    unit: str


@dataclass(frozen=True, slots=True)
class TwinRequest:
    action: str
    targets: list[str]
    params: dict[str, Any]
    preview_required: bool


@dataclass
class CityMap:
    zones: dict[str, dict[str, Any]] = field(default_factory=dict)          # brain zone id -> zone decl
    zone_of_node: dict[str, str] = field(default_factory=dict)              # twin node -> brain zone id
    nodes_by_zone: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    sensors: dict[str, SensorRoute] = field(default_factory=dict)          # twin device_id -> route
    actuators: dict[str, ActuatorRoute] = field(default_factory=dict)      # brain actuator id -> route
    units: dict[str, UnitRoute] = field(default_factory=dict)              # brain unit id -> route
    preview_required: dict[str, bool] = field(default_factory=dict)        # twin action -> flag
    calls_sensor: str = "emergency_calls"
    unit_action: str = "dispatch"
    destination_roles: list[str] = field(default_factory=list)

    # --- building ----------------------------------------------------------------------

    @classmethod
    def build(cls, nodes: list[dict[str, Any]], actions: dict[str, Any], cfg: dict[str, Any]) -> "CityMap":
        m = cls(calls_sensor=cfg["calls"]["sensor"], unit_action=cfg["units"]["action"],
                destination_roles=list(cfg["units"].get("destination_roles") or []))
        zone_cfg = cfg.get("zones") or {}
        by_id = {n["node_id"]: n for n in nodes}

        for n in nodes:
            zid = brain_id(n["zone"])
            m.zone_of_node[n["node_id"]] = zid
            m.nodes_by_zone.setdefault(zid, []).append(n)
            if zid not in m.zones:
                extra = zone_cfg.get(n["zone"], {})
                m.zones[zid] = {"zone_id": zid, "name": extra.get("name", n["zone"]),
                                **{k: extra[k] for k in ("type", "exposure") if k in extra}, "adjacent": []}
        for n in nodes:                                   # adjacency from the Twin's node neighbours
            here = m.zone_of_node[n["node_id"]]
            for other in n.get("neighbours", []):
                there = m.zone_of_node.get(other) if other in by_id else None
                if there and there != here:
                    for a, b in ((here, there), (there, here)):
                        if b not in m.zones[a]["adjacent"]:
                            m.zones[a]["adjacent"].append(b)
        for z in m.zones.values():
            z["adjacent"].sort()

        sensor_cfg = cfg.get("sensors") or {}
        for n in nodes:
            zid = m.zone_of_node[n["node_id"]]
            for s in n.get("sensors", []):
                sc = sensor_cfg.get(s["name"])
                if sc is None or s.get("channels"):       # not relayed, or split by channel (calls, units_free)
                    continue
                m.sensors[s["device_id"]] = SensorRoute(
                    sensor_id=brain_id(s["device_id"]), zone_id=zid, type=sc["type"], unit=sc["unit"],
                    scale=float(sc.get("scale", 1)), min=sc["min"], max=sc["max"], alert=sc.get("alert"))

        act_cfg = cfg.get("actuators") or {}
        for a in actions.get("actions", []):
            m.preview_required[a["action"]] = bool(a.get("preview_required"))
            if a["action"] == m.unit_action:
                for centre in a.get("target_nodes", []):
                    home = m.zone_of_node.get(centre)
                    if home is None:
                        continue
                    for utype, uc in cfg["units"]["types"].items():
                        for i in range(1, int(uc["count"]) + 1):
                            uid = f"unit-{brain_id(utype)}-{i:02d}" if len(a["target_nodes"]) == 1 \
                                else f"unit-{brain_id(utype)}-{brain_id(centre)}-{i:02d}"
                            m.units[uid] = UnitRoute(uid, utype, uc["twin_type"], centre, home)
                continue
            ac = act_cfg.get(a["action"])
            if ac is None:
                continue
            for node in a.get("target_nodes", []):
                if node not in m.zone_of_node:
                    continue
                aid = f"{brain_id(node)}-{ac['suffix']}"
                m.actuators[aid] = ActuatorRoute(aid, node, a["action"], ac["type"], m.zone_of_node[node],
                                                 dict(ac["actions"]))
        return m

    # --- Twin -> Brain -----------------------------------------------------------------

    def meta(self) -> dict[str, Any]:
        """The body fields of twin/meta (without id / timestamp / source)."""
        sensors = []
        for r in self.sensors.values():
            decl = {"sensor_id": r.sensor_id, "zone_id": r.zone_id, "type": r.type, "unit": r.unit,
                    "min": r.min, "max": r.max}
            if r.alert is not None:
                decl["alert"] = r.alert
            sensors.append(decl)
        actuators = [{"actuator_id": r.actuator_id, "type": r.type, "zone_id": r.zone_id,
                      "controls": [r.zone_id], "actions": sorted(r.actions),
                      "near": [s.sensor_id for dev, s in self.sensors.items() if dev.split(".", 1)[0] == r.node_id]}
                     for r in self.actuators.values()]
        units = [{"unit_id": u.unit_id, "type": u.type, "home_zone": u.home_zone} for u in self.units.values()]
        return {"zones": list(self.zones.values()), "sensors": sensors, "actuators": actuators, "units": units}

    def reading(self, r: dict[str, Any]) -> Relay | None:
        """One Twin reading -> the Brain reading, or None (not relayed, no value, or out of the Brain's range)."""
        route = self.sensors.get(r.get("device_id", ""))
        if route is None or r.get("value") is None:
            return None
        value = round(float(r["value"]) * route.scale, 6)
        return Relay(route.sensor_id, route.zone_id, route.type, value, route.unit)

    def call_rate(self, r: dict[str, Any]) -> tuple[str, str, str, float] | None:
        """(twin node, brain zone, category, calls/min) for an emergency-call rate reading, else None."""
        if r.get("sensor") != self.calls_sensor or r.get("value") is None or not r.get("channel"):
            return None
        zone = self.zone_of_node.get(r["node_id"])
        return (r["node_id"], zone, r["channel"], float(r["value"])) if zone else None

    # --- Brain -> Twin -----------------------------------------------------------------

    def is_target(self, target_id: str) -> bool:
        return target_id in self.actuators or target_id in self.units

    def command(self, cmd: dict[str, Any]) -> TwinRequest:
        """A Brain command body -> one Twin action. Raises CommandError with a reason for the ack."""
        target, action = cmd.get("target_id"), cmd.get("action")
        params = cmd.get("parameters") or {}
        if target in self.actuators:
            route = self.actuators[target]
            template = route.actions.get(action)
            if template is None:
                raise CommandError(f"action {action!r} not supported by {target} (known: {', '.join(sorted(route.actions))})")
            twin_params = {k: _fill(v, params) for k, v in template.items()}
            return TwinRequest(route.twin_action, [route.node_id], twin_params,
                               self.preview_required.get(route.twin_action, False))
        if target in self.units:
            unit = self.units[target]
            if action != "dispatch":
                raise CommandError(f"action {action!r} not supported for units by the Twin (only dispatch)")
            zone = params.get("zone_id")
            dest = self.destination(zone)
            if dest is None:
                raise CommandError(f"no Twin node in zone {zone!r} to dispatch to")
            return TwinRequest(self.unit_action, [unit.centre],
                               {"unit_type": unit.twin_type, "destination": dest, "units": 1},
                               self.preview_required.get(self.unit_action, False))
        raise CommandError(f"unknown target {target!r}")

    def destination(self, zone_id: Any) -> str | None:
        nodes = self.nodes_by_zone.get(zone_id) if isinstance(zone_id, str) else None
        if not nodes:
            return None
        for role in self.destination_roles:
            for n in nodes:
                if n.get("role") == role:
                    return n["node_id"]
        return nodes[0]["node_id"]


def _fill(value: Any, params: dict[str, Any]) -> Any:
    """A Twin param template: "{opening_pct}" -> Brain `opening` x 100; other values unchanged."""
    if value == "{opening_pct}":
        opening = params.get("opening", 1.0)
        if not isinstance(opening, (int, float)) or isinstance(opening, bool) or not 0 <= opening <= 1:
            raise CommandError(f"opening must be a number from 0 to 1, got {opening!r}")
        return round(float(opening) * 100, 1)
    return value
