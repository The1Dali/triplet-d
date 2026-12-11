"""The real Twin's jam is not a city-wide pattern (rush hour), even though it spreads over 4 of the 6 zones.

The real Twin's `real_jam` (scenario script defaults: 10-tick ramp, 40 held) starts at SH-05 (centre) and spreads to
SH-06 (old_town), TRF-02 and TRF-08 (north_hills) and TRF-06 (university). Live, three layers, 11 Dec 2026:
the Guardian cut SH-05 (untrusted), the neighbours stayed trusted. At 15:01 their speeds dropped in 2 zones and a
north-hills jam opened; at 15:12 they dropped in 3 zones (centre, north-hills, university), which met the default
city-wide share (0.5), so the jam was taken for rush hour and nothing opened. The real Twin has no rush hour: its
overlay asks for 5 of 6 zones (0.8). The mock city keeps 0.5 (scenario B1).
"""

from __future__ import annotations

import copy

import yaml

from src.common import config

from tests.detection.conftest import Bus, Clock
from tests.detection.test_suspect_corroboration import BASE, OVERLAYS, RealCity

# Live 11 Dec, run of 15:01 (Brain log): TRF-02 speed 22.8 km/h (calm about 33), TRF-08 27.3, congestion up 30-50 %.
SPREAD = {"avg-speed": 0.65, "congestion-index": 1.45}
NEIGHBOURS = ("sh-06", "trf-02", "trf-06", "trf-08")
RAMP = 10


def cfg(citywide_fraction: float | None = None) -> dict:
    c = copy.deepcopy(config.load("detection"))
    c["logging"] = {"file": None, "level": "ERROR"}
    for overlay in ("real-twin", "real-guardian"):
        c = config.merge(c, yaml.safe_load((OVERLAYS / overlay / "detection.yaml").read_text()))
    if citywide_fraction is not None:
        c["citywide"]["fraction"] = citywide_fraction
    return c


def run(c: dict) -> Bus:
    clock, bus = Clock(), Bus()
    city = RealCity(c, clock, bus)
    for s in city.sensors:
        city.verdict(s["sensor_id"], "trusted", 1.0)
    city.step(120)                                     # calm: baselines learned
    city.verdict_node("sh-05", "rejected", 0.2)        # the Guardian cuts the jammed camera (score 0.2, live)
    for tick in range(RAMP + 40):
        p = min(1.0, (tick + 1) / RAMP)
        for part, f in {"avg-speed": 0.25, "congestion-index": 2.0}.items():
            city.factor[f"sh-05-{part}"] = 1 + (f - 1) * p
        for node in NEIGHBOURS:
            for part, f in SPREAD.items():
                city.factor[f"{node}-{part}"] = 1 + (f - 1) * p
        city.step(1)
        if tick % 5 == 4:
            for node in NEIGHBOURS:
                city.verdict_node(node, "trusted", 1.0)
    return bus


def test_the_neighbours_are_in_four_zones():
    zones = {s["zone_id"] for s in RealCity(cfg(), Clock(), Bus()).sensors
             if s["sensor_id"].rsplit("-", 2)[0] in NEIGHBOURS + ("sh-05",) and s["sensor_id"] in BASE}
    assert len(zones) == 4


def test_default_share_takes_the_spread_jam_for_rush_hour():
    """Reproduces the live run of 15:12: with 0.5, the jam's own spread looks city-wide and nothing opens."""
    assert run(cfg(citywide_fraction=0.5)).incidents(status="opened", type="traffic_jam") == []


def test_real_twin_overlay_opens_the_jam_from_trusted_neighbours():
    assert cfg()["citywide"]["fraction"] == 0.8
    opened = run(cfg()).incidents(status="opened", type="traffic_jam")
    assert opened, "the trusted neighbours' jam should open"
    assert all(not any(e["source_id"].startswith("sh-05") for e in i["evidence"]) for i in opened)   # rejected camera unused


def test_mock_city_keeps_the_rush_hour_share():
    assert config.load("detection")["citywide"]["fraction"] == 0.5
