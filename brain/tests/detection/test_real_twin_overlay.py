"""Detection with the real-Twin overlay (config/overlays/real-twin/detection.yaml).

The real Twin's sensors are quiet (noise ~0.3 %) and drift slowly. These cases come from the
live run of 2026-12-03: false power_problem and fire incidents in calm, and a jam missed because
the Brain started in the middle of it. Each one is checked with the overlay, and the first ones
also show the old behaviour without it, so the test proves the overlay is what fixes them.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from src.common import config

OVERLAY = yaml.safe_load((Path(config.BRAIN_ROOT) / "config" / "overlays" / "real-twin" / "detection.yaml").read_text())
QUIET = 0.003                                     # the real Twin's relative noise


@pytest.fixture
def real_cfg(det_cfg):
    return config.merge(copy.deepcopy(det_cfg), OVERLAY)


def quiet_city(make_city, cfg):
    city = make_city(cfg=cfg)
    city.noise = QUIET
    city.trust_all()
    return city


def drift(start: int, ticks: int, frac: float):
    """A slow change of `frac` over `ticks` from tick `start`, then held."""
    return lambda n, zone, stype: 1 + frac * min(max(n - start, 0), ticks) / ticks


@pytest.mark.parametrize("use_overlay", [False, True])
def test_slow_power_drift_is_not_a_power_problem(make_city, bus, det_cfg, real_cfg, use_overlay):
    city = quiet_city(make_city, real_cfg if use_overlay else det_cfg)
    city.step(60)
    city.factors = lambda n, zone, stype: drift(61, 120, 0.2)(n, zone, stype) if stype == "power_load" and zone == "zone-03" else 1.0
    city.step(240)
    found = bus.incidents(status="opened", type="power_problem")
    if use_overlay:
        assert found == []
    else:
        assert found, "without the overlay a quiet sensor turns a +20 % drift into an incident (the bug)"


@pytest.mark.parametrize("use_overlay", [False, True])
def test_small_air_quality_bump_is_not_a_fire(make_city, bus, det_cfg, real_cfg, use_overlay):
    city = quiet_city(make_city, real_cfg if use_overlay else det_cfg)
    city.step(60)
    city.overrides[("zone-05", "air_quality")] = 24.0              # baseline 12, alert 150 (live: 13 -> 25)
    city.step(60)
    found = bus.incidents(status="opened", type="fire")
    if use_overlay:
        assert found == []
    else:
        assert found, "without the overlay one pm25 wobble opens a fire (the bug)"


def test_brain_started_during_a_jam_still_sees_it(make_city, bus, real_cfg):
    city = quiet_city(make_city, real_cfg)
    city.overrides[("zone-03", "traffic_speed")] = 8.0             # jammed from the first reading on
    city.overrides[("zone-03", "traffic_density")] = 180.0         # alert 150
    city.step(90)
    opened = bus.incidents(status="opened", type="traffic_jam")
    assert [i["zone_id"] for i in opened] == ["zone-03"]


def test_jam_without_peer_check_is_learned_as_normal(make_city, bus, real_cfg):
    cfg = copy.deepcopy(real_cfg)
    cfg["sensor"]["peer_check"]["types"] = []
    city = quiet_city(make_city, cfg)
    city.overrides[("zone-03", "traffic_speed")] = 8.0
    city.overrides[("zone-03", "traffic_density")] = 180.0
    city.step(90)
    assert bus.incidents(status="opened", type="traffic_jam") == [], "the bug the peer check fixes"


def test_real_jam_after_warmup_still_opens(make_city, bus, real_cfg):
    city = quiet_city(make_city, real_cfg)
    city.step(60)
    city.overrides[("zone-01", "traffic_speed")] = 9.0
    city.overrides[("zone-01", "traffic_density")] = 180.0
    city.step(60)
    assert [i["zone_id"] for i in bus.incidents(status="opened", type="traffic_jam")] == ["zone-01"]


def test_flood_at_alert_still_opens(make_city, bus, real_cfg):
    city = quiet_city(make_city, real_cfg)
    city.step(60)
    city.overrides[("zone-01", "water_level")] = lambda n: min(2.0, 0.4 + 0.05 * (n - 60))
    city.step(60)
    assert [i["zone_id"] for i in bus.incidents(status="opened", type="flood")] == ["zone-01"]


def test_fire_with_a_call_still_opens(make_city, bus, real_cfg):
    city = quiet_city(make_city, real_cfg)
    city.step(60)
    city.overrides[("zone-05", "air_quality")] = 60.0
    city.call("zone-05", "fire", "smoke from a warehouse")
    city.step(20)
    assert [i["zone_id"] for i in bus.incidents(status="opened", type="fire")] == ["zone-05"]


def hovering_jam(n: int, zone: str, stype: str) -> float:
    """Live run 2026-12-08, trf-04 in port: a jam that drops ~45 %, then hovers between a 20 % and a
    31 % drop for a minute, right at min_drop_frac (0.3)."""
    if zone != "zone-03" or n <= 60:
        return 1.0
    if n <= 100:
        return {"traffic_speed": 0.55, "traffic_density": 1.9}.get(stype, 1.0)
    hover = (0.67, 0.68, 0.67, 0.78, 0.79, 0.78, 0.68, 0.67, 0.80, 0.78)[n % 10]   # 32-33 % / 20-22 % drops
    return {"traffic_speed": hover, "traffic_density": 1.6}.get(stype, 1.0)


@pytest.mark.parametrize("keep", [None, 0.15])
def test_jam_hovering_at_the_drop_threshold_stays_one_incident(make_city, bus, real_cfg, keep):
    cfg = copy.deepcopy(real_cfg)
    rule = cfg["incidents"]["traffic_jam"]["sensors"]["traffic_speed"]
    if keep is None:
        rule.pop("keep_drop_frac", None)                 # the old behaviour: one threshold to open and to stay
    else:
        assert rule["keep_drop_frac"] == keep            # the shipped setting
    city = quiet_city(make_city, cfg)
    city.factors = hovering_jam
    city.step(220)
    opened = bus.incidents(status="opened", type="traffic_jam")
    assert opened and all(i["zone_id"] == "zone-03" for i in opened)
    if keep is None:
        assert len(opened) > 1, "without keep_drop_frac the hovering jam closes and reopens (the bug)"
    else:
        assert len(opened) == 1
