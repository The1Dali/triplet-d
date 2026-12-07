"""config/relay.yaml: where the Guardian lives, how our zones and sensors are named on his side."""
import os
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..settings import TWIN_ROOT, ConfigError

DEFAULT_RELAY_CONFIG = "config/relay.yaml"
SENSOR_KINDS = ("traffic_camera", "water_level", "flow_meter")      # the three that convert cleanly (see envelope.py)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")        # a typo in the file is an error, not a silently ignored line


class GuardianCfg(_Strict):
    url: str
    contract_version: str = "1.0"


class TwinCfg(_Strict):
    url: str


class ServerCfg(_Strict):
    host: str
    port: int = Field(ge=1, le=65535)


class SenderCfg(_Strict):
    poll_seconds: float = Field(default=0.5, gt=0)
    batch_max: int = Field(default=500, ge=1, le=1000)         # the Guardian takes at most 1000 per request
    timeout_seconds: float = Field(default=5.0, gt=0)


class RelayConfig(_Strict):
    guardian: GuardianCfg
    twin: TwinCfg
    server: ServerCfg
    zones: dict[str, str] = Field(min_length=1)
    sensor_ids: dict[str, str]
    intervals_seconds: dict[str, float]
    sender: SenderCfg = SenderCfg()

    @field_validator("intervals_seconds")
    @classmethod
    def _intervals(cls, value: dict[str, float]) -> dict[str, float]:
        if set(value) != set(SENSOR_KINDS):
            raise ValueError(f"intervals_seconds must name exactly {list(SENSOR_KINDS)}, got {sorted(value)}")
        if any(v <= 0 for v in value.values()):
            raise ValueError("every interval must be more than 0 seconds")
        return value

    @field_validator("sensor_ids")
    @classmethod
    def _templates(cls, value: dict[str, str]) -> dict[str, str]:
        if set(value) != set(SENSOR_KINDS):
            raise ValueError(f"sensor_ids must name exactly {list(SENSOR_KINDS)}, got {sorted(value)}")
        for kind, template in value.items():
            if "{node}" not in template:
                raise ValueError(f"sensor_ids.{kind} must contain {{node}}, otherwise every node gets the same id")
        return value


def load_relay_config(path: Path | str | None = None) -> RelayConfig:
    """Read the relay settings. Fails with a message that says what to fix."""
    p = Path(path or os.environ.get("TWIN_RELAY_CONFIG") or DEFAULT_RELAY_CONFIG)
    if not p.is_absolute():
        p = TWIN_ROOT / p
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"Relay config file not found: {p}") from None
    except yaml.YAMLError as exc:
        raise ConfigError(f"Relay config is not valid YAML ({p}): {exc}") from None
    try:
        return RelayConfig.model_validate(raw)
    except Exception as exc:
        raise ConfigError(f"Relay config {p} has problems: {exc}") from None
