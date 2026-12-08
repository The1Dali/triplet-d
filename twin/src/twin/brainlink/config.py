"""config/brainlink.yaml: the Brain's broker and key files, our provisional zones and sensors.

Addresses and file paths live here, never in code. Key files hold the text of the Brain's HMAC
keys (32 random bytes written as hex by the Brain's tools/setup.py); only their paths are here.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from ..settings import TWIN_ROOT, ConfigError

DEFAULT_BRAINLINK_CONFIG = "config/brainlink.yaml"
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")        # a typo in the file is an error, not a silently ignored line


class BrokerCfg(_Strict):
    host: str
    port: int = Field(ge=1, le=65535)
    ca_file: str
    username: str
    password_file: str
    client_id: str = "twin-link"             # not the mock Twin's "twin-mock": a repeated id makes the broker drop the older client
    keepalive_s: int = Field(default=30, ge=1)           # the Brain's own value (brain/config/broker.yaml)
    reconnect_min_s: float = Field(default=1.0, gt=0)    # wait before the first reconnect attempt
    reconnect_max_s: float = Field(default=30.0, gt=0)   # the wait grows up to this

    @model_validator(mode="after")
    def _check_waits(self):
        if self.reconnect_min_s > self.reconnect_max_s:
            raise ValueError("reconnect_min_s is greater than reconnect_max_s")
        return self


class TwinCfg(_Strict):
    url: str = "http://127.0.0.1:8000"       # the Twin we read from (same address as `server` in twin.yaml)


class KeysCfg(_Strict):
    twin_brain: str
    twin_guardian: str


class ZoneCfg(_Strict):
    id: str
    type: str
    exposure: str

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        if not ID_PATTERN.fullmatch(value):
            raise ValueError(f"zone id {value!r} must match {ID_PATTERN.pattern}")
        return value


class SensorCfg(_Strict):
    type: str
    unit: str
    scale: float = 1.0
    min: float
    max: float
    alert: float | None = None


class BrainlinkConfig(_Strict):
    broker: BrokerCfg
    twin: TwinCfg = TwinCfg()
    keys: KeysCfg
    include_actuators: bool = False
    publish_city: bool = True
    clock_tolerance_s: float = Field(default=2.0, ge=0)
    zones: dict[str, ZoneCfg] = Field(min_length=1)
    sensors: dict[str, SensorCfg] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_ranges(self):
        for name, sensor in self.sensors.items():
            if sensor.min > sensor.max:
                raise ValueError(f"sensor {name!r} has min {sensor.min} greater than max {sensor.max}")
        return self


def resolve(path: str | os.PathLike[str]) -> Path:
    """Make a config path absolute (relative paths start at twin/, like config/relay.yaml)."""
    p = Path(path)
    return p if p.is_absolute() else TWIN_ROOT / p


def load_brainlink_config(path: Path | str | None = None) -> BrainlinkConfig:
    """Read the Brain link settings. Fails with a message that says what to fix."""
    p = Path(path or os.environ.get("TWIN_BRAINLINK_CONFIG") or DEFAULT_BRAINLINK_CONFIG)
    if not p.is_absolute():
        p = TWIN_ROOT / p
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"Brain link config file not found: {p}") from None
    except yaml.YAMLError as exc:
        raise ConfigError(f"Brain link config is not valid YAML ({p}): {exc}") from None
    try:
        return BrainlinkConfig.model_validate(raw)
    except ValidationError as exc:
        lines = [f"  {'.'.join(str(part) for part in error['loc'])}: {error['msg']}" for error in exc.errors()]
        raise ConfigError(f"Brain link config {p} has problems:\n" + "\n".join(lines)) from None


def load_key(path: str | os.PathLike[str]) -> bytes:
    """Read an HMAC key file the way the Brain does: stripped UTF-8 text, re-encoded as UTF-8.

    The message names the file only when it is missing or empty, never the key itself.
    """
    p = resolve(path)
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"Key file not found: {p}") from None
    except OSError as exc:
        raise ConfigError(f"Key file cannot be read ({p}): {exc}") from None
    text = text.strip()
    if not text:
        raise ConfigError(f"Key file is empty: {p}")
    return text.encode("utf-8")
