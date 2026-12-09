"""Ids between the real Guardian (as fed by the Twin team's relay) and the Brain.

The relay names a sensor `{prefix}-{node}` with the Twin node in lower case (twin/config/relay.yaml `sensor_ids`):
`cam-trf-01` is the traffic camera at TRF-01 and carries three Twin sensors (speed, vehicle count, congestion),
`wl-wat-01` the water level at WAT-01. The Brain's ids come from the Twin's `NODE.sensor` names (twin bridge):
`trf-01-avg-speed`, `wat-01-water-level`.
"""

from __future__ import annotations

from src.twin_bridge.mapping import brain_id


class GuardianIds:
    def __init__(self, sensors: dict[str, list[str]], zones: dict[str, str] | None = None):
        self.sensors = {p: list(names) for p, names in sensors.items()}
        self.zones = dict(zones or {})

    def split(self, guardian_id: str) -> tuple[str, str] | None:
        """`cam-trf-01` -> ("cam", "trf-01"); None for an id that does not follow the relay's pattern."""
        prefix, _, node = guardian_id.partition("-")
        if not node or prefix not in self.sensors:
            return None
        return prefix, node

    def brain_sensors(self, guardian_id: str) -> list[str]:
        parts = self.split(guardian_id)
        if parts is None:
            return []
        prefix, node = parts
        return [brain_id(f"{node}.{name}") for name in self.sensors[prefix]]

    def brain_devices(self, guardian_id: str) -> list[str]:
        """A contained Guardian device -> Brain ids. Sensors map as above; anything else (the Guardian's own
        actuator names, callers) has no Brain id and is left out."""
        return self.brain_sensors(guardian_id)

    def brain_zone(self, guardian_zone: str | None) -> str | None:
        if guardian_zone is None:
            return None
        return self.zones.get(guardian_zone, guardian_zone)
