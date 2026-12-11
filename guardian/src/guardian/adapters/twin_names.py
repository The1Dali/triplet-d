"""Preparatory translation between Twin-derived names and Twin sensor/actuator names."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from guardian.config import TwinNames

_BRAIN_ACTUATOR_ID = re.compile(r"(?P<node>[a-z0-9]+(?:-[a-z0-9]+)*)-(?P<suffix>[a-z0-9]+)\Z")
_NODE_NAME = re.compile(r"[^a-z0-9]+")


class TwinNameError(ValueError):
    """A Twin-derived identifier or action has no configured mapping."""


@dataclass(frozen=True, slots=True)
class TwinActuationRequest:
    action: str
    targets: tuple[str, ...]
    params: dict[str, Any]
    preview_required: bool


class TwinNameAdapter:
    """Translate Brain metadata names into the Twin's native actuate arguments.

    The adapter is preparatory: the live Brain command path must call Guardian before this mapping is used.
    """

    def __init__(self, names: TwinNames) -> None:
        self.names = names

    def guardian_sensor_id(self, twin_device_id: str) -> str:
        node_id, separator, sensor_name = twin_device_id.partition(".")
        prefix = self.names.sensors.get(sensor_name)
        if not separator or not node_id or prefix is None:
            raise TwinNameError(f"unmapped Twin sensor device id {twin_device_id!r}")
        normalized_node = _NODE_NAME.sub("-", node_id.lower()).strip("-")
        if not normalized_node:
            raise TwinNameError(f"invalid Twin node id in {twin_device_id!r}")
        return f"{prefix}-{normalized_node}"

    def actuator_request(
        self,
        actuator_id: str,
        brain_action: str,
        parameters: Mapping[str, Any] | None = None,
    ) -> TwinActuationRequest:
        if actuator_id.startswith("unit-"):
            raise TwinNameError("dispatch-unit targets need a separate Twin city mapping")
        match = _BRAIN_ACTUATOR_ID.fullmatch(actuator_id)
        if match is None:
            raise TwinNameError(f"invalid Twin-derived Brain actuator id {actuator_id!r}")

        route = self.names.actuators.get(match.group("suffix"))
        if route is None:
            raise TwinNameError(f"unmapped Twin actuator suffix {match.group('suffix')!r}")
        template = route.actions.get(brain_action)
        if template is None:
            raise TwinNameError(f"action {brain_action!r} is not mapped for {actuator_id!r}")

        source_params = dict(parameters or {})
        needs_opening = any(value == "{opening_pct}" for value in template.values())
        allowed_params = {"opening"} if needs_opening else set()
        unexpected = set(source_params) - allowed_params
        if unexpected:
            raise TwinNameError(f"unsupported Brain parameters: {', '.join(sorted(unexpected))}")

        twin_params: dict[str, Any] = {}
        for key, value in template.items():
            if value == "{opening_pct}":
                opening = source_params.get("opening", 1.0)
                if isinstance(opening, bool) or not isinstance(opening, (int, float)) or not 0 <= opening <= 1:
                    raise TwinNameError("opening must be a number from 0 to 1")
                twin_params[key] = round(float(opening) * 100, 1)
            elif isinstance(value, str) and ("{" in value or "}" in value):
                raise TwinNameError(f"unsupported Twin parameter template for {key!r}")
            else:
                twin_params[key] = value

        return TwinActuationRequest(
            action=route.twin_action,
            targets=(match.group("node").upper(),),
            params=twin_params,
            preview_required=route.preview_required,
        )
