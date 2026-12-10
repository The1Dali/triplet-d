"""Translate the Guardian's containment orders into calls the Twin understands. Pure functions only.

The Guardian names a sensor with the id it sees in our readings (`wl-wat-01`, `cam-trf-01`). The Twin names one
sensor at one node (`WAT-01.water_level`). The templates in config/relay.yaml say how the first is built; the
Twin's own sensor names are fixed in config/twin.yaml.
"""
from collections.abc import Collection, Mapping

from .config import RelayConfig, SENSOR_KINDS

# Guardian action -> the Twin tool that carries it out.
ACTION_TOOL = {
    "isolate_sensor": "isolate_sensor",
    "quarantine_device": "quarantine_device",
    "clear_quarantine": "release_device",
}

# Guardian sensor type -> the Twin sensor name(s) that represent it (see config/twin.yaml).
# A traffic camera is three Twin devices; the other two kinds are one device each.
KIND_SENSOR = {
    "traffic_camera": ["vehicle_count", "avg_speed", "congestion_index"],
    "water_level": "water_level",
    "flow_meter": "flow_rate",
}


def tool_for_action(action: str) -> str | None:
    """The Twin tool for one Guardian action, or None when the action is not ours."""
    return ACTION_TOOL.get(action)


def device_for_sensor(sensor_id: object, config: RelayConfig, node_sensors: Mapping[str, Collection[str]]) -> list[str] | None:
    """The Twin device ids for one Guardian sensor id, or None if no template matches or the node lacks any of them."""
    if not isinstance(sensor_id, str) or not sensor_id:
        return None
    for kind in SENSOR_KINDS:
        prefix, _, suffix = config.sensor_ids[kind].partition("{node}")
        if not sensor_id.startswith(prefix) or not sensor_id.endswith(suffix):
            continue
        if len(sensor_id) <= len(prefix) + len(suffix):
            continue
        end = len(sensor_id) - len(suffix) if suffix else len(sensor_id)
        node = sensor_id[len(prefix):end].upper()
        sensors = KIND_SENSOR[kind]
        if isinstance(sensors, str):
            sensors = [sensors]
        present = node_sensors.get(node, ())
        if all(sensor in present for sensor in sensors):
            return [f"{node}.{sensor}" for sensor in sensors]
    return None


def twin_args(tool: str, devices: list[str], reason: str | None) -> dict[str, object]:
    """The arguments for one Twin containment tool. release_device has no reason argument."""
    if tool == "release_device":
        return {"device_ids": devices}
    args: dict[str, object] = {"device_ids": devices}
    if reason is not None:
        args["reason"] = reason
    return args
