"""Our readings and our city -> the Brain's message bodies and topics.

The Brain learns the city from `twin/meta` and then expects a reading on
`city/{zone}/sensor/{type}/{sensor_id}`. Names on the Brain's side use only lowercase letters,
digits and single dashes (`brain_id`); topic and body ids are made with that same rule.

A reading is sent only when it can be understood: a null or non-finite value, a channel value, a
sensor we do not announce, or a zone we do not announce is skipped and counted in SKIPPED.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from .config import BrainlinkConfig, ZoneCfg

SKIPPED: Counter[str] = Counter()
_NOT_ID = re.compile(r"[^a-z0-9]+")


def reset_skipped() -> None:
    """Clear the skip counts (tests and a fresh run)."""
    SKIPPED.clear()


def brain_id(text: str) -> str:
    """Lowercase; every run of characters outside a-z0-9 becomes one dash; no leading/trailing dash."""
    return _NOT_ID.sub("-", text.lower()).strip("-")


def _zone(cfg: BrainlinkConfig, name: str) -> ZoneCfg | None:
    """Find a zone by our name, or by the Brain's zone id."""
    zone = cfg.zones.get(name)
    if zone is not None:
        return zone
    return next((candidate for candidate in cfg.zones.values() if candidate.id == name), None)


@dataclass(frozen=True, slots=True)
class SensorFact:
    """One sensor of the city: our node, our zone name, our sensor name."""

    node_id: str
    zone: str
    sensor: str


@dataclass(frozen=True, slots=True)
class ActuatorFact:
    """One actuator of the city: our node, our zone name and the actions it can carry out."""

    node_id: str
    zone: str
    actions: tuple[str, ...] | list[str] | set[str] | str


def _actions(actions: tuple[str, ...] | list[str] | set[str] | str) -> tuple[str, ...]:
    return (actions,) if isinstance(actions, str) else tuple(actions)


def reading_message(
    reading: Mapping[str, Any],
    zone_name: str,
    cfg: BrainlinkConfig,
    seq: int,
    msg_id: str,
) -> tuple[str, dict[str, Any]] | None:
    """(topic, body) for one reading, or None when it is skipped (and counted in SKIPPED)."""
    value = reading.get("value")
    if value is None:
        SKIPPED["no_value"] += 1
        return None
    if isinstance(value, bool) or not math.isfinite(value):
        SKIPPED["not_finite"] += 1
        return None
    if reading.get("channel") is not None:
        SKIPPED["channel"] += 1
        return None
    sensor = reading.get("sensor")
    sensor_cfg = cfg.sensors.get(sensor)
    if sensor_cfg is None:
        SKIPPED["unknown_sensor"] += 1
        return None
    zone_cfg = _zone(cfg, zone_name)
    if zone_cfg is None:
        SKIPPED["unknown_zone"] += 1
        return None

    sensor_id = brain_id(f"{reading['node_id']}-{sensor}")
    body = {
        "id": msg_id,
        "timestamp": reading["timestamp"],
        "source": "twin",
        "correlation_id": reading.get("reading_id"),
        "seq": seq,
        "sensor_id": sensor_id,
        "zone_id": zone_cfg.id,
        "type": sensor_cfg.type,
        "value": round(float(value) * sensor_cfg.scale, 4),
        "unit": sensor_cfg.unit,
        "origin": "simulated",
    }
    topic = f"city/{zone_cfg.id}/sensor/{sensor_cfg.type}/{sensor_id}"
    return topic, body


def _zone_items(zone_names: Mapping[str, str] | Iterable[str] | str) -> list[tuple[str, str | None]]:
    """(our zone name, display name) pairs; a plain list uses the zone name as the display name."""
    if isinstance(zone_names, str):
        return [(zone_names, zone_names)]
    if isinstance(zone_names, Mapping):
        return list(zone_names.items())
    return [(name, name) for name in zone_names]


def city_message(
    zone_names: Mapping[str, str] | Iterable[str] | str,
    sensors: Iterable[SensorFact],
    actuators: Iterable[ActuatorFact],
    cfg: BrainlinkConfig,
    msg_id: str,
    timestamp: str,
) -> dict[str, Any]:
    """Body for `twin/meta`: the city as the Brain needs it. Units are always empty for now."""
    zones: list[dict[str, Any]] = []
    for name, display_name in _zone_items(zone_names):
        zone_cfg = _zone(cfg, name)
        if zone_cfg is None:
            continue
        zones.append({"zone_id": zone_cfg.id, "name": display_name,
                      "type": zone_cfg.type, "exposure": zone_cfg.exposure})

    sensor_decls: list[dict[str, Any]] = []
    for fact in sensors:
        sensor_cfg = cfg.sensors.get(fact.sensor)
        zone_cfg = _zone(cfg, fact.zone)
        if sensor_cfg is None or zone_cfg is None:
            continue
        declaration = {
            "sensor_id": brain_id(f"{fact.node_id}-{fact.sensor}"),
            "zone_id": zone_cfg.id,
            "type": sensor_cfg.type,
            "unit": sensor_cfg.unit,
            "min": sensor_cfg.min,
            "max": sensor_cfg.max,
        }
        if sensor_cfg.alert is not None:
            declaration["alert"] = sensor_cfg.alert
        sensor_decls.append(declaration)

    body: dict[str, Any] = {
        "id": msg_id,
        "timestamp": timestamp,
        "source": "twin",
        "zones": zones,
        "sensors": sensor_decls,
        "units": [],
    }
    if cfg.include_actuators:
        actuator_decls: list[dict[str, Any]] = []
        for fact in actuators:
            if "set_valve_position" not in _actions(fact.actions):
                continue
            zone_cfg = _zone(cfg, fact.zone)
            if zone_cfg is None:
                continue
            actuator_decls.append({
                "actuator_id": brain_id(fact.node_id),
                "type": "valve",
                "zone_id": zone_cfg.id,
                "controls": [zone_cfg.id],
                "actions": ["open", "close"],
            })
        body["actuators"] = actuator_decls
    return body
