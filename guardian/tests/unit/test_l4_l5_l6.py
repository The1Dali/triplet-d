"""L4 dynamics (+ baseline + drift), L5 corroboration, L6 liveness/rate: pass and fail cases."""

from __future__ import annotations

import shutil
from collections import deque
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from guardian.config import Condition, ConfigError, load_config
from guardian.detectors.crosscheck import condition_holds
from guardian.ingest.state_store import HistEntry
from guardian.models import ContainmentRecord, Status, Verdict
from tests.conftest import CONFIG_DIR, Harness, make_settings
from tests.unit.helpers import T0, reading


def _seed(h: Harness, sensor_id: str, stype: str, zone: str, value: dict[str, Any], n: int = 30,
          status: Status = Status.trusted, self_consistent: bool = True) -> None:
    """Pretend a sensor has history, an EWMA and a latest verdict."""
    g = h.g
    for i in range(n):
        r = reading(sensor_id, stype, zone, value, seq=i + 1, dt=i)
        g.state.accept(r, h.clock.now())
        g.state.get(sensor_id).history.append(HistEntry(r.ts, r.value, status))  # type: ignore[union-attr]
        if status == Status.trusted:
            g.state.set_lkg(r)
            g.dynamics.learn(r)
    s = g.state.get(sensor_id)
    assert s is not None
    s.latest_verdict = Verdict(verdict_id=f"v-{sensor_id}", sensor_id=sensor_id, sequence_no=n, status=status,
                               trust_score=1.0, ts=T0, expires_at=T0, zone_id=zone,
                               self_consistent=self_consistent)


def _set_latest_traffic_reading(h: Harness, sensor_id: str, zone: str, value: dict[str, Any],
                                dt: int, status: Status = Status.trusted, seq: int = 4) -> None:
    s = h.g.state.get(sensor_id)
    assert s is not None
    r = reading(sensor_id, "traffic_camera", zone, value, seq=seq, dt=dt)
    h.g.state.accept(r, h.clock.now())
    s.history.append(HistEntry(r.ts, r.value, status))
    s.latest_verdict = Verdict(verdict_id=f"v-{sensor_id}", sensor_id=sensor_id, sequence_no=seq, status=status,
                               trust_score=1.0, ts=T0, expires_at=T0, zone_id=zone,
                               self_consistent=True)


def test_l4_rate_zscore_flatline(harness: Harness) -> None:
    g = harness.g
    _seed(harness, "wl-port-03", "water_level", "zone-07", {"level_m": 0.4}, n=10)
    reasons = {r.reason_code for r in g.dynamics.check(reading(value={"level_m": 1.8}, seq=99, dt=12))}
    assert "rate_of_change" in reasons
    assert all(r.passed for r in g.dynamics.check(reading(value={"level_m": 0.401}, seq=99, dt=12)))
    # z-score needs min_history trusted samples
    _seed(harness, "fm-port-01", "flow_meter", "zone-07", {"flow_rate_m3s": 1.2}, n=25)
    res = g.dynamics.check(reading("fm-port-01", "flow_meter", value={"flow_rate_m3s": 1.6}, seq=99, dt=1000))
    assert {r.reason_code for r in res} == {"zscore_outlier"}
    # flatline: 50 identical values including this one
    _seed(harness, "aq-port-01", "air_quality", "zone-07", {"aqi": 42.0, "smoke": False}, n=49)
    res = g.dynamics.check(reading("aq-port-01", "air_quality", value={"aqi": 42.0, "smoke": False}, seq=99, dt=50))
    assert any(r.reason_code == "flatline" for r in res)
    # a dry rain gauge at its floor is not frozen
    _seed(harness, "rg-port-01", "rain_gauge", "zone-07", {"rainfall_mm_h": 0.0}, n=60)
    res = g.dynamics.check(reading("rg-port-01", "rain_gauge", value={"rainfall_mm_h": 0.0}, seq=99, dt=61))
    assert all(r.passed for r in res)
    assert g.dynamics.check(reading("new-sensor"))[0].passed


def test_l4_baseline_and_slow_drift(harness: Harness) -> None:
    g = harness.g
    hour = (T0.hour + 1) % 24
    for i in range(300):
        g.baseline.update("wl-x", "level_m", hour, 0.40 + (0.01 if i % 2 else -0.01))
    assert g.baseline.zscore("wl-x", "level_m", hour, 0.40, 0.0) is not None
    assert g.baseline.zscore("wl-x", "level_m", (hour + 1) % 24, 0.40, 0.0) is None
    _seed(harness, "wl-x", "water_level", "zone-07", {"level_m": 0.4}, n=1)
    res = g.dynamics.check(reading("wl-x", value={"level_m": 0.9}, seq=99, dt=100))
    assert any(r.reason_code == "baseline_deviation" for r in res)
    drift = []
    for _ in range(60):  # sub-threshold, same sign, every time
        drift = g.dynamics.check(reading("wl-x", value={"level_m": 0.425}, seq=99, dt=100))
    assert any(r.reason_code == "slow_drift" for r in drift)
    assert not g.baseline.observe_deviation("wl-x", "level_m", 50.0)  # an event resets the drift window
    g.baseline.freeze("wl-x")
    before = g.baseline.buckets[("wl-x", "level_m", hour)][0]
    g.baseline.update("wl-x", "level_m", hour, 9.0)
    assert g.baseline.buckets[("wl-x", "level_m", hour)][0] == before
    assert g.baseline.export(harness.tmp, T0).exists()


def test_condition_ops() -> None:
    c = Condition
    assert condition_holds(c(field="x", op=">", value=1), {"x": 2}, None)
    assert not condition_holds(c(field="x", op=">", value=1), {}, None)
    assert condition_holds(c(field="x", op="in", value=["fire"]), {"x": "fire"}, None)
    assert condition_holds(c(field="f", op="dev", center=50, value=0.5), {"f": 49.2}, None)
    assert condition_holds(c(field="l", op="jump_pct", value=30), {"l": 140}, {"l": 100})
    assert not condition_holds(c(field="l", op="jump_pct", value=30), {"l": 140}, None)


def test_l5_corroboration(harness: Harness) -> None:
    g, l5 = harness.g, harness.g.pipeline.l5
    flood = reading(value={"level_m": 1.8}, dt=30)
    assert l5.is_notable(flood) and not l5.is_notable(reading(dt=30))
    res, agree = l5.check(flood, claim_event=True)
    assert res[0].reason_code == "insufficient_corroboration" and agree == 0
    for sid, z in (("rg-port-01", "zone-07"), ("rg-res-01", "zone-08")):
        _seed(harness, sid, "rain_gauge", z, {"rainfall_mm_h": 0.0}, n=3)
    _seed(harness, "fm-port-01", "flow_meter", "zone-07", {"flow_rate_m3s": 1.2}, n=3)
    res, agree = l5.check(flood, claim_event=True)
    assert {r.reason_code for r in res} == {"no_rainfall_corroboration", "no_flow_corroboration"}
    assert all(r.severity == "strong" for r in res) and agree == 0
    res, agree = l5.check(reading(dt=30), claim_event=False)
    assert res[0].reason_code == "corroborated" and agree == 3
    # contained or untrusted sources do not vote
    g.containment.records[("fm-port-01", "isolation")] = ContainmentRecord(
        device_id="fm-port-01", kind="isolation", reason="t", since=T0)
    g.state.get("rg-res-01").latest_verdict.status = Status.untrusted  # type: ignore[union-attr]
    res, agree = l5.check(reading(dt=30), claim_event=False)
    assert res[0].reason_code == "insufficient_corroboration" and agree == 1
    # tie: one for, one against
    _seed(harness, "rg-ind-01", "rain_gauge", "zone-dip-1-2", {"rainfall_mm_h": 20.0}, n=3)
    res, _ = l5.check(reading(dt=30), claim_event=False)
    assert res[0].reason_code == "corroboration_inconclusive"


def test_l5_water_witnesses_require_current_verdict(harness: Harness) -> None:
    g, l5 = harness.g, harness.g.pipeline.l5
    flood = {"level_m": 1.8}
    for sid, stype, zone, value in (
        ("rg-port-01", "rain_gauge", "zone-07", {"rainfall_mm_h": 20.0}),
        ("fm-port-01", "flow_meter", "zone-07", {"flow_rate_m3s": 10.0}),
        ("wl-port-01", "water_level", "zone-07", flood),
    ):
        _seed(harness, sid, stype, zone, value, n=3)

    candidate = reading("wl-wat-01", "water_level", "zone-07", flood, seq=4, dt=30)
    results, agree = l5.check(candidate, claim_event=True)
    assert results[0].reason_code == "corroborated" and agree == 3

    water_witness = g.state.get("wl-port-01")
    assert water_witness is not None and water_witness.latest_verdict is not None
    water_witness.latest_verdict.sequence_no = 2
    results, agree = l5.check(candidate, claim_event=True)
    assert results[0].reason_code == "corroborated" and agree == 2


async def test_pipeline_rejects_wat01_fake_reading_with_water_witnesses(
        harness: Harness, envelope: Callable[..., dict[str, Any]]) -> None:
    _seed(harness, "wl-wat-01", "water_level", "zone-07", {"level_m": 0.4}, n=3)
    _seed(harness, "rg-port-01", "rain_gauge", "zone-07", {"rainfall_mm_h": 0.0}, n=3)
    _seed(harness, "fm-port-01", "flow_meter", "zone-07", {"flow_rate_m3s": 0.1}, n=3)
    _seed(harness, "wl-port-01", "water_level", "zone-07", {"level_m": 0.4}, n=3)

    verdict = (await harness.push(envelope(
        sensor_id="WAT-01.water_level", sensor_type="water_level", zone_id="zone-07",
        value={"level_m": 1.8}, seq=4, ts=T0 + timedelta(seconds=15),
    )))[0]

    assert verdict["reading_ref"]["sensor_id"] == "wl-wat-01"
    assert verdict["status"] == "untrusted"
    assert "rate_of_change" in verdict["reasons"]
    assert "no_rainfall_corroboration" in verdict["reasons"]
    assert "no_flow_corroboration" in verdict["reasons"]
    assert "no_upstream_level_corroboration" in verdict["reasons"]


def test_l5_rejects_traffic_trend_config_without_noise_floor(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    shutil.copytree(CONFIG_DIR, config_dir)
    thresholds = config_dir / "thresholds.yaml"
    text = thresholds.read_text(encoding="utf-8")
    text = text.replace(", noise_floor: 2}", "}", 1)
    thresholds.write_text(text, encoding="utf-8")

    with pytest.raises(ConfigError, match=r"noise_floor is required"):
        load_config(config_dir, make_settings(tmp_path))


def test_l5_real_jam_uses_adjacent_port_camera(harness: Harness) -> None:
    jam = {"vehicle_count": 120, "avg_speed_kmh": 8.0, "congestion_score": 0.9}
    _seed(harness, "cam-trf-07", "traffic_camera", "zone-dip-1-2", jam, n=3)
    _seed(harness, "cam-trf-04", "traffic_camera", "zone-07", jam, n=3)

    candidate = reading("cam-trf-01", "traffic_camera", "zone-dip-1-2", jam, dt=30)
    results, agreeing_sources = harness.g.pipeline.l5.check(candidate, claim_event=True)

    assert results[0].reason_code == "corroborated"
    assert agreeing_sources == 2


def test_l5_local_jam_trends_ignore_distant_calm_cameras(harness: Harness) -> None:
    baseline = {"vehicle_count": 40, "avg_speed_kmh": 45.0, "congestion_score": 0.3}
    spread = {"vehicle_count": 68, "avg_speed_kmh": 32.0, "congestion_score": 0.5}
    calm = {"vehicle_count": 35, "avg_speed_kmh": 45.0, "congestion_score": 0.15}
    for sid, zone in (("cam-trf-07", "zone-dip-1-2"), ("cam-trf-04", "zone-07")):
        _seed(harness, sid, "traffic_camera", zone, baseline, n=3)
        _set_latest_traffic_reading(harness, sid, zone, spread, dt=29)
    far_zones = ["zone-03", "zone-03", "zone-08", "zone-08", "zone-07", "zone-07", "zone-dip-1-2"]
    for i, zone in enumerate(far_zones, 1):
        _seed(harness, f"cam-far-{i:02d}", "traffic_camera", zone, calm, n=3)

    candidate = reading("cam-trf-01", "traffic_camera", "zone-dip-1-2",
                        {"vehicle_count": 104, "avg_speed_kmh": 15.1, "congestion_score": 0.73},
                        seq=28, dt=30)
    results, agreeing_sources = harness.g.pipeline.l5.check(candidate, claim_event=True)

    assert results[0].reason_code == "corroborated"
    assert agreeing_sources == 2


async def test_pipeline_trusts_rate_flagged_jam_with_local_trend_support(
        harness: Harness, envelope: Callable[..., dict[str, Any]]) -> None:
    target_baseline = {"vehicle_count": 31, "avg_speed_kmh": 45.3, "congestion_score": 0.147}
    peer_baseline = {"vehicle_count": 40, "avg_speed_kmh": 45.0, "congestion_score": 0.3}
    peer_spread = {"vehicle_count": 68, "avg_speed_kmh": 32.0, "congestion_score": 0.5}
    calm = {"vehicle_count": 35, "avg_speed_kmh": 45.0, "congestion_score": 0.15}
    _seed(harness, "cam-trf-01", "traffic_camera", "zone-dip-1-2", target_baseline, n=3)
    for sid, zone in (("cam-trf-07", "zone-dip-1-2"), ("cam-trf-04", "zone-07")):
        _seed(harness, sid, "traffic_camera", zone, peer_baseline, n=3)
        _set_latest_traffic_reading(harness, sid, zone, peer_spread, dt=11)
    for i, zone in enumerate(("zone-03", "zone-08", "zone-07", "zone-dip-1-2"), 1):
        _seed(harness, f"cam-far-{i:02d}", "traffic_camera", zone, calm, n=3)

    verdict = (await harness.push(envelope(
        sensor_id="cam-trf-01", sensor_type="traffic_camera", zone_id="zone-dip-1-2",
        value={"vehicle_count": 104, "avg_speed_kmh": 15.1, "congestion_score": 0.73},
        seq=4, ts=T0 + timedelta(seconds=12),
    )))[0]

    target = harness.g.state.get("cam-trf-01")
    assert verdict["status"] == "trusted"
    assert target is not None and target.latest_verdict is not None
    assert target.latest_verdict.corroborating_sources == 2 and not target.latest_verdict.notable


async def test_pipeline_keeps_isolated_spoof_untrusted_despite_distant_jams(
        harness: Harness, envelope: Callable[..., dict[str, Any]]) -> None:
    target_baseline = {"vehicle_count": 31, "avg_speed_kmh": 45.3, "congestion_score": 0.147}
    calm = {"vehicle_count": 35, "avg_speed_kmh": 45.0, "congestion_score": 0.15}
    distant_jam = {"vehicle_count": 120, "avg_speed_kmh": 8.0, "congestion_score": 0.9}
    _seed(harness, "cam-trf-01", "traffic_camera", "zone-dip-1-2", target_baseline, n=3)
    # Neighbours are reporting on time (same sequence as the spoofed reading) and stay calm: a genuine,
    # decidable disagreement, not a cycle-behind lag, so the lone spoof is untrusted now, not merely suspect.
    for sid, zone in (("cam-trf-07", "zone-dip-1-2"), ("cam-trf-04", "zone-07")):
        _seed(harness, sid, "traffic_camera", zone, calm, n=3)
        _set_latest_traffic_reading(harness, sid, zone, calm, dt=11)
    for i, zone in enumerate(("zone-03", "zone-08", "zone-07", "zone-dip-1-2"), 1):
        _seed(harness, f"cam-far-{i:02d}", "traffic_camera", zone, distant_jam, n=3)

    verdict = (await harness.push(envelope(
        sensor_id="cam-trf-01", sensor_type="traffic_camera", zone_id="zone-dip-1-2",
        value=distant_jam, seq=4, ts=T0 + timedelta(seconds=12),
    )))[0]

    assert verdict["status"] == "untrusted"
    assert "no_neighbour_congestion_corroboration" in verdict["reasons"]


async def test_pipeline_defers_jam_to_suspect_when_neighbours_a_cycle_behind(
        harness: Harness, envelope: Callable[..., dict[str, Any]]) -> None:
    # Real jam, cameras all on a ~10 s cadence: the target's jam reading is judged before its road
    # neighbours' same-sequence readings land, so they are still one cycle behind and show no rise yet.
    # The verdict cannot be decided, so it defers to suspect (not untrusted) and the Brain corroborates.
    target_baseline = {"vehicle_count": 31, "avg_speed_kmh": 45.3, "congestion_score": 0.147}
    calm = {"vehicle_count": 35, "avg_speed_kmh": 45.0, "congestion_score": 0.15}
    jam = {"vehicle_count": 104, "avg_speed_kmh": 15.1, "congestion_score": 0.73}
    _seed(harness, "cam-trf-01", "traffic_camera", "zone-dip-1-2", target_baseline, n=3)
    for sid, zone in (("cam-trf-07", "zone-dip-1-2"), ("cam-trf-04", "zone-07")):
        _seed(harness, sid, "traffic_camera", zone, calm, n=3)  # latest at seq 3, a cycle behind

    verdict = (await harness.push(envelope(
        sensor_id="cam-trf-01", sensor_type="traffic_camera", zone_id="zone-dip-1-2",
        value=jam, seq=4, ts=T0 + timedelta(seconds=12),
    )))[0]

    assert verdict["status"] == "suspect"
    assert "neighbour_corroboration_pending" in verdict["reasons"]
    assert "no_neighbour_congestion_corroboration" not in verdict["reasons"]


def test_l5_distant_jams_do_not_corroborate_an_isolated_camera(harness: Harness) -> None:
    calm = {"vehicle_count": 35, "avg_speed_kmh": 45.0, "congestion_score": 0.15}
    jam = {"vehicle_count": 120, "avg_speed_kmh": 8.0, "congestion_score": 0.9}
    for sid, zone in (("cam-trf-07", "zone-dip-1-2"), ("cam-trf-04", "zone-07")):
        _seed(harness, sid, "traffic_camera", zone, calm, n=3)
    for i, zone in enumerate(("zone-03", "zone-03", "zone-08", "zone-08", "zone-07", "zone-07"), 1):
        _seed(harness, f"cam-far-{i:02d}", "traffic_camera", zone, jam, n=3)

    candidate = reading("cam-trf-01", "traffic_camera", "zone-dip-1-2", jam, seq=28, dt=30)
    results, agreeing_sources = harness.g.pipeline.l5.check(candidate, claim_event=True)

    assert results[0].reason_code == "no_neighbour_congestion_corroboration"
    assert agreeing_sources == 0


def test_l5_jam_defers_when_neighbours_a_cycle_behind(harness: Harness) -> None:
    calm = {"vehicle_count": 35, "avg_speed_kmh": 45.0, "congestion_score": 0.15}
    jam = {"vehicle_count": 104, "avg_speed_kmh": 15.1, "congestion_score": 0.73}
    # Both neighbours report on cadence but are one sequence behind (seq 3) and still calm: their rise
    # has not landed yet, so corroboration is not decidable and the result is pending, not a strong fail.
    for sid, zone in (("cam-trf-07", "zone-dip-1-2"), ("cam-trf-04", "zone-07")):
        _seed(harness, sid, "traffic_camera", zone, calm, n=3)

    candidate = reading("cam-trf-01", "traffic_camera", "zone-dip-1-2", jam, seq=4, dt=12)
    results, agreeing_sources = harness.g.pipeline.l5.check(candidate, claim_event=True)

    assert results[0].reason_code == "neighbour_corroboration_pending"
    assert results[0].severity == "low"
    assert agreeing_sources == 0


def test_l5_persistent_timestamp_lag_expires_after_two_received_cycles_even_with_sequence_gaps(
        harness: Harness) -> None:
    calm = {"vehicle_count": 35, "avg_speed_kmh": 45.0, "congestion_score": 0.15}
    jam = {"vehicle_count": 104, "avg_speed_kmh": 15.1, "congestion_score": 0.73}
    peers = (("cam-trf-07", "zone-dip-1-2"), ("cam-trf-04", "zone-07"))
    for sid, zone in peers:
        _seed(harness, sid, "traffic_camera", zone, calm, n=3)

    l5 = harness.g.pipeline.l5
    # A missing message or deliberate sequence skip still counts as a new observed target-camera cycle.
    for sequence, dt in ((4, 12), (7, 22)):
        candidate = reading("cam-trf-01", "traffic_camera", "zone-dip-1-2", jam, seq=sequence, dt=dt)
        results, _ = l5.check(candidate, claim_event=True)
        assert results[0].reason_code == "neighbour_corroboration_pending"
        for sid, zone in peers:
            _set_latest_traffic_reading(harness, sid, zone, calm, dt=dt, seq=sequence)

    candidate = reading("cam-trf-01", "traffic_camera", "zone-dip-1-2", jam, seq=10, dt=32)
    results, _ = l5.check(candidate, claim_event=True)
    assert results[0].reason_code == "neighbour_corroboration_timeout"
    assert results[0].severity == "hard"
    assert harness.g.pipeline.scorer.score(results).status == Status.untrusted


def test_l5_old_traffic_neighbor_is_not_pending(harness: Harness) -> None:
    calm = {"vehicle_count": 35, "avg_speed_kmh": 45.0, "congestion_score": 0.15}
    jam = {"vehicle_count": 104, "avg_speed_kmh": 15.1, "congestion_score": 0.73}
    for sid, zone in (("cam-trf-07", "zone-dip-1-2"), ("cam-trf-04", "zone-07")):
        _seed(harness, sid, "traffic_camera", zone, calm, n=3)

    candidate = reading("cam-trf-01", "traffic_camera", "zone-dip-1-2", jam, seq=4, dt=30)
    results, _ = harness.g.pipeline.l5.check(candidate, claim_event=True)
    assert results[0].reason_code == "no_neighbour_congestion_corroboration"
    assert results[0].severity == "strong"


def test_l5_caught_up_disagreement_prevents_traffic_deferral(harness: Harness) -> None:
    calm = {"vehicle_count": 35, "avg_speed_kmh": 45.0, "congestion_score": 0.15}
    jam = {"vehicle_count": 104, "avg_speed_kmh": 15.1, "congestion_score": 0.73}
    _seed(harness, "cam-trf-07", "traffic_camera", "zone-dip-1-2", calm, n=3)
    _seed(harness, "cam-trf-04", "traffic_camera", "zone-07", calm, n=3)
    pending_peer = harness.g.state.get("cam-trf-07")
    assert pending_peer is not None and pending_peer.latest_reading is not None
    _set_latest_traffic_reading(harness, "cam-trf-04", "zone-07", calm, dt=12)

    candidate = reading("cam-trf-01", "traffic_camera", "zone-dip-1-2", jam, seq=4, dt=12)
    assert (candidate.ts - pending_peer.latest_reading.ts).total_seconds() == 10
    results, agree = harness.g.pipeline.l5.check(candidate, claim_event=True)
    assert results[0].reason_code == "no_neighbour_congestion_corroboration"
    assert results[0].severity == "strong" and agree == 0


def test_l5_calm_target_does_not_defer_for_lagging_traffic_peers(harness: Harness) -> None:
    jam = {"vehicle_count": 104, "avg_speed_kmh": 15.1, "congestion_score": 0.9}
    calm = {"vehicle_count": 35, "avg_speed_kmh": 45.0, "congestion_score": 0.15}
    for sid, zone in (("cam-trf-07", "zone-dip-1-2"), ("cam-trf-04", "zone-07")):
        _seed(harness, sid, "traffic_camera", zone, jam, n=3)

    candidate = reading("cam-trf-01", "traffic_camera", "zone-dip-1-2", calm, seq=4, dt=12)
    results, agree = harness.g.pipeline.l5.check(candidate, claim_event=False)
    assert results[0].reason_code == "no_neighbour_congestion_corroboration"
    assert results[0].severity == "strong" and agree == 0


async def _push_three_lagging_traffic_cycles(
        harness: Harness, envelope: Callable[..., dict[str, Any]],
        baseline: dict[str, Any], target: dict[str, Any]) -> list[dict[str, Any]]:
    _seed(harness, "cam-trf-01", "traffic_camera", "zone-dip-1-2", baseline, n=3)
    peers = (("cam-trf-07", "zone-dip-1-2"), ("cam-trf-04", "zone-07"))
    calm = {"vehicle_count": 35, "avg_speed_kmh": 45.0, "congestion_score": 0.15}
    for sid, zone in peers:
        _seed(harness, sid, "traffic_camera", zone, calm, n=3)

    verdicts: list[dict[str, Any]] = []
    elapsed = 0.0
    for sequence, dt in ((4, 12), (5, 22), (6, 32)):
        harness.clock.advance(dt - elapsed)
        elapsed = float(dt)
        verdicts.extend(await harness.push(envelope(
            sensor_id="cam-trf-01", sensor_type="traffic_camera", zone_id="zone-dip-1-2",
            value=target, seq=sequence, ts=T0 + timedelta(seconds=dt),
        )))
        if sequence < 6:
            for sid, zone in peers:
                _set_latest_traffic_reading(harness, sid, zone, calm, dt=dt, seq=sequence)
    return verdicts


async def test_slow_local_jam_timeout_is_untrusted_without_spoof_isolation(
        harness: Harness, envelope: Callable[..., dict[str, Any]]) -> None:
    baseline = {"vehicle_count": 100, "avg_speed_kmh": 12.0, "congestion_score": 0.79}
    slow_jam = {"vehicle_count": 101, "avg_speed_kmh": 11.9, "congestion_score": 0.81}

    verdicts = await _push_three_lagging_traffic_cycles(harness, envelope, baseline, slow_jam)
    final = verdicts[-1]

    assert [v["status"] for v in verdicts] == ["suspect", "suspect", "untrusted"]
    assert "neighbour_corroboration_timeout" in final["reasons"]
    assert not harness.g.containment.is_isolated("cam-trf-01")
    assert not any(signal.type == "spoofing" and signal.source == "cam-trf-01"
                   for signal in harness.g.correlator.signals)
    assert any(signal.type == "corroboration_fail" and signal.source == "cam-trf-01"
               for signal in harness.g.correlator.signals)


async def test_lone_spoof_is_untrusted_but_not_isolated_by_timeout_alone(
        harness: Harness, envelope: Callable[..., dict[str, Any]]) -> None:
    baseline = {"vehicle_count": 31, "avg_speed_kmh": 45.3, "congestion_score": 0.147}
    spoof = {"vehicle_count": 104, "avg_speed_kmh": 15.1, "congestion_score": 0.9}

    verdicts = await _push_three_lagging_traffic_cycles(harness, envelope, baseline, spoof)
    final = verdicts[-1]

    assert [v["status"] for v in verdicts] == ["suspect", "suspect", "untrusted"]
    assert "neighbour_corroboration_timeout" in final["reasons"]
    assert "rate_of_change" not in final["reasons"]
    assert not harness.g.containment.is_isolated("cam-trf-01")
    assert not any(signal.type == "spoofing" and signal.source == "cam-trf-01"
                   for signal in harness.g.correlator.signals)


def test_l5_untrusted_or_stale_traffic_neighbors_cannot_corroborate(harness: Harness) -> None:
    baseline = {"vehicle_count": 40, "avg_speed_kmh": 45.0, "congestion_score": 0.3}
    spread = {"vehicle_count": 68, "avg_speed_kmh": 32.0, "congestion_score": 0.5}
    neighbors = (("cam-trf-07", "zone-dip-1-2", Status.trusted),
                 ("cam-trf-04", "zone-07", Status.untrusted))
    for sid, zone, status in neighbors:
        _seed(harness, sid, "traffic_camera", zone, baseline, n=3, status=status)
        _set_latest_traffic_reading(harness, sid, zone, spread, dt=29, status=status)
    harness.g.state.get("cam-trf-07").stale = True  # type: ignore[union-attr]

    candidate = reading("cam-trf-01", "traffic_camera", "zone-dip-1-2",
                        {"vehicle_count": 104, "avg_speed_kmh": 15.1, "congestion_score": 0.73},
                        seq=28, dt=30)
    results, agreeing_sources = harness.g.pipeline.l5.check(candidate, claim_event=True)

    assert results[0].reason_code == "insufficient_corroboration"
    assert agreeing_sources == 0


def test_l5_one_trusted_local_trend_is_not_enough(harness: Harness) -> None:
    baseline = {"vehicle_count": 40, "avg_speed_kmh": 45.0, "congestion_score": 0.3}
    spread = {"vehicle_count": 68, "avg_speed_kmh": 32.0, "congestion_score": 0.5}
    for sid, zone, status in (("cam-trf-07", "zone-dip-1-2", Status.trusted),
                              ("cam-trf-04", "zone-07", Status.untrusted)):
        _seed(harness, sid, "traffic_camera", zone, baseline, n=3, status=status)
        _set_latest_traffic_reading(harness, sid, zone, spread, dt=29, status=status)

    candidate = reading("cam-trf-01", "traffic_camera", "zone-dip-1-2",
                        {"vehicle_count": 104, "avg_speed_kmh": 15.1, "congestion_score": 0.73},
                        seq=28, dt=30)
    results, agreeing_sources = harness.g.pipeline.l5.check(candidate, claim_event=True)

    assert results[0].reason_code == "insufficient_corroboration"
    assert agreeing_sources == 1


def test_l5_unverdict_local_camera_readings_do_not_count(harness: Harness) -> None:
    baseline = {"vehicle_count": 40, "avg_speed_kmh": 45.0, "congestion_score": 0.3}
    spread = {"vehicle_count": 68, "avg_speed_kmh": 32.0, "congestion_score": 0.5}
    for sid, zone in (("cam-trf-07", "zone-dip-1-2"), ("cam-trf-04", "zone-07")):
        _seed(harness, sid, "traffic_camera", zone, baseline, n=3)
        r = reading(sid, "traffic_camera", zone, spread, seq=4, dt=29)
        harness.g.state.accept(r, harness.clock.now())

    candidate = reading("cam-trf-01", "traffic_camera", "zone-dip-1-2",
                        {"vehicle_count": 104, "avg_speed_kmh": 15.1, "congestion_score": 0.73},
                        seq=28, dt=30)
    results, agreeing_sources = harness.g.pipeline.l5.check(candidate, claim_event=True)

    assert results[0].reason_code == "insufficient_corroboration"
    assert agreeing_sources == 0


def test_l5_second_caller(harness: Harness) -> None:
    g, l5 = harness.g, harness.g.pipeline.l5
    calls = g.state.zone_calls.setdefault("zone-07", deque())
    calls.append((T0, "c1", "alice", "fire"))
    calls.append((T0, "c2", "bob", "fire"))
    _seed(harness, "aq-port-01", "air_quality", "zone-07", {"aqi": 260.0, "smoke": True}, n=2)
    call = reading("ec-gw-07", "emergency_call", value={"call_id": "c3", "incident_type": "fire", "caller_id": "carol"})
    res, agree = l5.check(call, claim_event=True)
    assert res[0].reason_code == "corroborated" and agree == 3
    assert l5.rule_key(call) == "emergency_call:fire"


def test_l6_liveness(harness: Harness) -> None:
    g, l6 = harness.g, harness.g.liveness
    call = {"call_id": "c1", "incident_type": "medical", "caller_id": "a"}
    assert l6.check(reading("ec-gw-07", "emergency_call", value=call))[0].passed
    dup = l6.check(reading("ec-gw-07", "emergency_call", value=call))[0]
    assert dup.reason_code == "duplicate_call" and dup.severity == "hard"
    for i in range(2, 7):
        res = l6.check(reading("ec-gw-07", "emergency_call", value={**call, "call_id": f"c{i}"}))
    assert [r.reason_code for r in res] == ["call_flood", "needs_corroboration"]
    # message rate
    for i in range(7):
        g.state.accept(reading(seq=i + 1), harness.clock.now())
    assert l6.check(reading(seq=8))[0].reason_code == "rate_exceeded"
    # staleness
    s = g.state.get("wl-port-03")
    assert s is not None and not l6.is_stale(s)
    harness.clock.advance(11)
    assert [x.sensor_id for x in l6.tick()] == ["wl-port-03"] and s.stale
    assert l6.tick() == []
    ec = g.state.sensor("ec-gw-07", "emergency_call", "zone-07")
    assert l6.interval(ec) is None and not l6.is_stale(ec)
    s.last_seen = None
    assert l6.is_stale(s)  # recovered but not heard from: unknown
