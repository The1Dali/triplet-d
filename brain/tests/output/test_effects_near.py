"""Effect check on the actuator's own site (`near` in twin/meta).

Live run 2026-12-03: trf-01-signal and trf-07-signal are both in `industrial`; the speed rise at
TRF-01 confirmed the command to trf-07 too. With `near`, each signal is judged on its own node.
"""

from __future__ import annotations

from src.output.effects import EffectTracker

SPEC = {"kind": "actuator", "type": "traffic_signal", "action": "priority", "metric": "traffic_speed",
        "expect": "rises", "min_delta": 3}


def tracker():
    t = EffectTracker({"enabled": True, "window_s": 30, "checks": [SPEC]})
    for sid in ("trf-01-avg-speed", "trf-07-avg-speed"):
        t.add_reading(sid, "industrial", "traffic_speed", 8.0, 0.0)
    return t


def test_near_limits_the_check_to_the_own_site():
    t = tracker()
    c = t.start("cmd-7", SPEC, ["industrial"], 1.0, sensors=["trf-07-avg-speed", "trf-07-congestion-index"])
    assert set(c.start) == {"trf-07-avg-speed"}
    t.arm("cmd-7", 2.0)
    t.add_reading("trf-01-avg-speed", "industrial", "traffic_speed", 20.0, 3.0)     # the OTHER signal's road
    ok, failed = t.evaluate(3.0)
    assert ok == [] and failed == []
    t.add_reading("trf-07-avg-speed", "industrial", "traffic_speed", 12.0, 4.0)
    ok, _ = t.evaluate(4.0)
    assert [c.seen["sensor_id"] for c in ok] == ["trf-07-avg-speed"]


def test_without_near_the_whole_zone_counts():
    t = tracker()
    c = t.start("cmd-1", SPEC, ["industrial"], 1.0)
    assert set(c.start) == {"trf-01-avg-speed", "trf-07-avg-speed"}


def test_near_without_a_sensor_of_the_metric_falls_back_to_the_zone():
    t = tracker()
    c = t.start("cmd-1", SPEC, ["industrial"], 1.0, sensors=["trf-01-congestion-index"])
    assert set(c.start) == {"trf-01-avg-speed", "trf-07-avg-speed"}
