"""Envelope → internal Reading. Coerces int to float for float fields so detectors see one numeric type."""

from __future__ import annotations

import re

from guardian.adapters.schemas import Envelope
from guardian.config import SensorRegistry
from guardian.models import Reading

_TWIN_METADATA_ID = re.compile(r"(?P<node>[A-Za-z0-9-]+)\.(?P<sensor>[A-Za-z][A-Za-z0-9_]*)$")
_TWIN_SENSOR_PREFIXES = {"water_level": "wl", "flow_rate": "fm"}


def _guardian_sensor_id(sensor_id: str) -> str:
    match = _TWIN_METADATA_ID.fullmatch(sensor_id)
    if match is None:
        return sensor_id
    node, sensor = match.groups()
    prefix = _TWIN_SENSOR_PREFIXES.get(sensor.lower())
    return f"{prefix}-{node.lower()}" if prefix else sensor_id


def normalize(env: Envelope, registry: SensorRegistry, source: str = "twin") -> Reading:
    reading = env.to_reading(source)
    reading.sensor_id = _guardian_sensor_id(reading.sensor_id)
    fields = registry.sensor_types[reading.sensor_type].fields
    for name, fs in fields.items():
        if fs.type == "float":
            reading.value[name] = float(reading.value[name])
    return reading
