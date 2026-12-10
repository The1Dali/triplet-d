"""T3: replayed readings (valid HMAC, repeated sequence_no) are untrusted; an agreed sequence_reset is not."""

from __future__ import annotations

from typing import Any, Callable

from tests.conftest import Harness, assert_in_order, ev


async def test_t03_replay_and_sequence_reset(city: Harness) -> None:
    city.sim.inject("replay", {"sensor_id": "wl-port-03"})
    verdicts = await city.step()
    v = city.of("wl-port-03", verdicts)[0]
    assert v["status"] == "untrusted" and v["reasons"] == ["replay"]

    city.sim.inject("sequence_reset", {"sensor_id": "wl-port-03"})
    verdicts = await city.advance(10)
    after = city.of("wl-port-03", verdicts)
    assert after[0]["reading_ref"]["sequence_no"] == 1
    assert all(x["status"] != "untrusted" and "replay" not in x["reasons"] for x in after)

    assert_in_order(city.events(), [
        ev("verdict", "verdict", sensor_id="wl-port-03", status="untrusted"),
        ev("alert", "replay"),
        ev("system", "sequence_reset", sensor_id="wl-port-03"),
        ev("verdict", "verdict", sensor_id="wl-port-03"),
    ])


async def test_t03_sequence_reset_starts_fresh_sensor_history(
    harness: Harness, envelope: Callable[..., dict[str, Any]]
) -> None:
    first = await harness.push(envelope(sensor_id="wl-port-03", seq=28, value={"level_m": 0.351},
                                        ts=harness.clock.now()))
    assert first[0]["status"] == "trusted"

    harness.clock.advance(5)
    reset = await harness.push(envelope(sensor_id="wl-port-03", seq=1, value={"level_m": 0.438},
                                        ts=harness.clock.now(), sequence_reset=True))

    assert reset[0]["status"] == "trusted"
    assert "rate_of_change" not in reset[0]["reasons"]
    state = harness.g.state.get("wl-port-03")
    assert state is not None
    assert state.last_seq == 1 and state.last_ts == harness.clock.now()
    assert state.lkg is not None and state.lkg.value["level_m"] == 0.438
    assert len(state.history) == len(state.arrivals) == 1
    assert state.ewma["level_m"][2] == 1
