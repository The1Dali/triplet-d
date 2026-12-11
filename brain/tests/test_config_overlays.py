"""BRAIN_CONFIG_OVERLAY: one folder, or several comma-separated, merged in order (docker, then real-twin)."""

from __future__ import annotations

import pytest

from src.common import config


@pytest.fixture
def overlays(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "broker.yaml").write_text("host: broker\nport: 1111\n")
    (tmp_path / "b" / "broker.yaml").write_text("port: 2222\n")

    def use(value):
        monkeypatch.setenv("BRAIN_CONFIG_OVERLAY", value)
        config.load.cache_clear()
        return config.load("broker")
    yield use, tmp_path
    config.load.cache_clear()


def test_one_overlay(overlays):
    use, d = overlays
    b = use(str(d / "a"))
    assert (b["host"], b["port"]) == ("broker", 1111)
    assert "keepalive_s" in b                              # the base file is still there


def test_several_overlays_merge_in_order(overlays):
    use, d = overlays
    b = use(f"{d / 'a'}, {d / 'b'}")
    assert (b["host"], b["port"]) == ("broker", 2222)       # b wins on port, a's host stays


def test_missing_overlay_file_is_ignored(overlays):
    use, d = overlays
    assert use(str(d / "b"))["host"] == "127.0.0.1"           # b has no host: the base value stays
    assert use(str(d / "nothing-here"))["port"] == 8883


def test_the_guardian_gate_is_on_with_the_real_guardian_only(monkeypatch):
    """Base config: off (mock Guardian). The real-Guardian overlay (run.py --real-guardian, the root compose): on,
    with the rest of the gate's settings kept."""
    try:
        monkeypatch.delenv("BRAIN_CONFIG_OVERLAY", raising=False)
        config.load.cache_clear()
        assert config.load("twin-bridge")["guardian_gate"]["enabled"] is False
        monkeypatch.setenv("BRAIN_CONFIG_OVERLAY", "config/overlays/docker,config/overlays/real-twin,config/overlays/real-guardian")
        config.load.cache_clear()
        gate = config.load("twin-bridge")["guardian_gate"]
        assert gate["enabled"] is True and gate["check_sensors"]["signal"] == "cam"
    finally:
        config.load.cache_clear()
