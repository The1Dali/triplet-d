from pathlib import Path

import yaml

from twin.relay.config import load_relay_config

CONFIG = Path(__file__).resolve().parents[1] / "config"


def _load(name):
    return yaml.safe_load((CONFIG / name).read_text(encoding="utf-8"))


def test_compose_copy_differs_only_in_three_addresses():
    base = _load("relay.yaml")
    copy = _load("relay.compose.yaml")
    base["guardian"]["url"] = "http://guardian:8100"
    base["twin"]["url"] = "http://twin:8000"
    base["server"]["host"] = "0.0.0.0"
    assert copy == base


def test_compose_copy_loads_and_points_at_the_guardian_service():
    config = load_relay_config(CONFIG / "relay.compose.yaml")
    assert config.guardian.url == "http://guardian:8100"
