"""The relay's sender: a real Twin (with the relay key) on one side, the STAND-IN Guardian reading door on the other.

The stand-in (mocks/standin_guardian_door.py) is written from the Guardian's card, not from his code. These tests show the
relay does what the card says. They do not show his real Guardian accepts it: that needs his code.
"""
import asyncio
import contextlib
import socket
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import httpx2
import pytest
import uvicorn
from conftest import KEYS, run_twin
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from twin.generator import generate
from twin.relay.app import create_relay_app
from twin.relay.city import node_zones
from twin.relay.config import GuardianCfg, TwinCfg, load_relay_config
from twin.relay.secrets import RelaySecrets, load_relay_secrets
from twin.relay.sender import Sender
from twin.relay.twin_reader import TwinReader
from twin.settings import ConfigError, Secrets, Settings, load_config

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mocks"))
from standin_guardian_door import create_app as standin_door  # noqa: E402

RELAY_KEY, API, HMAC = "relay-test-key", "standin-api-key", "standin-hmac-key"
CFG = load_relay_config()
ZONES, FINGERPRINT = node_zones(load_config())
_TOPOLOGY, _ = generate(load_config())
CAMERAS = sum(1 for n in _TOPOLOGY.nodes if {"vehicle_count", "avg_speed", "congestion_index"} <= {s.name for s in n.sensors})
WATER = sum(1 for n in _TOPOLOGY.nodes if any(s.name == "water_level" for s in n.sensors))      # every water node has a flow meter too


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def serve(app, port: int | None = None):
    """Any ASGI app on a real port in a background thread (the same way conftest.run_twin does it)."""
    port = port or free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)


@pytest.fixture
def twin(config):
    """A fresh Twin with the relay key. The clock stands still; tests move it by setting the tick."""
    with run_twin(Settings(config=config, secrets=Secrets(**KEYS, relay=RELAY_KEY))) as (url, app):
        yield url, app.state.sim


def guardian_app(sim, hmac=HMAC, api=API, window_s=30.0):
    return standin_door(api, hmac, clock=lambda: sim.clock.time_of(sim.tick), window_s=window_s)


def make_sender(twin_url, guardian_url, *, hmac=HMAC, api=API, fingerprint=FINGERPRINT, fast=False):
    secrets = RelaySecrets(TWIN_KEY_RELAY=RELAY_KEY, TWIN_HMAC_KEY=hmac, TWIN_API_KEY=api, _env_file=None)
    cfg = CFG.model_copy(update={"guardian": GuardianCfg(url=guardian_url), "twin": TwinCfg(url=twin_url)})
    if fast:
        cfg = cfg.model_copy(update={"sender": cfg.sender.model_copy(update={"poll_seconds": 0.05})})
    return Sender(cfg, secrets, ZONES, fingerprint)


async def one_round(sender, twin_url) -> int:
    async with TwinReader(twin_url, RELAY_KEY) as reader:
        return await sender.run_once(reader)


def kinds(app) -> dict[str, int]:
    out: dict[str, int] = {}
    for env in app.state.received:
        out[env["sensor_type"]] = out.get(env["sensor_type"], 0) + 1
    return out


@contextlib.asynccontextmanager
async def connect(url, key):
    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {key}"})
    async with Client(streamable_http_client(url + "/mcp", http_client=http)) as client:
        yield client


# ------------------------------------------------------------------ the normal path
async def test_the_first_round_sends_every_sensor_and_every_reading_is_trusted(twin):
    url, sim = twin
    sim.tick = 10
    door = guardian_app(sim)
    with serve(door) as g_url:
        s = make_sender(url, g_url)
        assert await one_round(s, url) == CAMERAS + 2 * WATER
    assert kinds(door) == {"traffic_camera": CAMERAS, "water_level": WATER, "flow_meter": WATER}
    assert s.stats["verdicts"] == {"trusted": CAMERAS + 2 * WATER} and s.stats["errors"] == {} and s.stats["dropped"] == 0
    assert s.guardian_state == "ok" and s.last_push_utc


async def test_asking_again_in_the_same_tick_sends_nothing_new(twin):
    url, sim = twin
    sim.tick = 10
    door = guardian_app(sim)
    with serve(door) as g_url:
        s = make_sender(url, g_url)
        await one_round(s, url)
        assert await one_round(s, url) == 0
    assert len(door.state.received) == CAMERAS + 2 * WATER


async def test_later_ticks_follow_the_guardians_intervals(twin):
    """Water and flow every 5 s, cameras every 10 s."""
    url, sim = twin
    door = guardian_app(sim)
    with serve(door) as g_url:
        s = make_sender(url, g_url)
        sent = {}
        for tick in (10, 12, 15, 17, 20):
            sim.tick = tick
            sent[tick] = await one_round(s, url)
    assert sent == {10: CAMERAS + 2 * WATER, 12: 0, 15: 2 * WATER, 17: 0, 20: CAMERAS + 2 * WATER}
    assert s.stats["verdicts"] == {"trusted": sum(sent.values())}                # rising sequence numbers: no replay verdict anywhere


async def test_the_stream_survives_a_twin_restart_when_the_clock_follows_real_time(twin):
    """A restart: same run id, tick 0 again, but (with clock.start: now) a LATER time. The relay flags a reset."""
    url, sim = twin
    sim.tick = 10
    door = guardian_app(sim)
    with serve(door) as g_url:
        s = make_sender(url, g_url)
        await one_round(s, url)
        sim.clock.start += timedelta(hours=1)                  # what a restart with clock.start: now looks like
        sim.tick = 0
        assert await one_round(s, url) == CAMERAS + 2 * WATER
    resets = [e for e in door.state.received if e["sequence_reset"] and e["sequence_no"] > 1]
    assert len(resets) == CAMERAS + 2 * WATER
    assert s.stats["verdicts"] == {"trusted": 2 * (CAMERAS + 2 * WATER)}


# ------------------------------------------------------------------ what the Guardian can say back
async def test_a_wrong_shared_secret_makes_every_reading_untrusted_and_nothing_crashes(twin):
    url, sim = twin
    sim.tick = 10
    with serve(guardian_app(sim, hmac="a-different-secret")) as g_url:
        s = make_sender(url, g_url)
        await one_round(s, url)
    assert s.stats["verdicts"] == {"untrusted": CAMERAS + 2 * WATER}


async def test_a_refused_api_key_is_reported_and_the_readings_are_dropped_and_counted(twin):
    url, sim = twin
    sim.tick = 10
    with serve(guardian_app(sim, api="the-right-key")) as g_url:
        s = make_sender(url, g_url, api="the-wrong-key")
        await one_round(s, url)
    assert "refused our API key" in s.guardian_state and s.stats["dropped"] == CAMERAS + 2 * WATER
    assert s.stats["envelopes_sent"] == 0
    assert "the-wrong-key" not in str(s.status())                 # the key never shows up in what the relay reports


async def test_a_guardian_that_is_down_costs_dropped_readings_not_a_crash_and_the_stream_resumes(twin):
    url, sim = twin
    sim.tick = 10
    port = free_port()
    s = make_sender(url, f"http://127.0.0.1:{port}")
    await one_round(s, url)                                    # nobody listens on that port
    assert s.guardian_state.startswith("unreachable") and s.stats["dropped"] == CAMERAS + 2 * WATER
    door = guardian_app(sim)
    with serve(door, port):
        sim.tick = 15
        await one_round(s, url)
    assert s.guardian_state == "ok"
    first = {e["sensor_id"]: e for e in door.state.received}["wl-wat-04"]
    assert first["sequence_no"] == 2 and first["sequence_reset"] is False       # the dropped one used number 1: a gap, never a repeat
    assert s.stats["verdicts"] == {"trusted": 2 * WATER}


async def test_the_guardian_cutting_a_sensor_off_stops_it_being_sent(twin):
    """The Twin keeps an isolated device off the readings, so the relay never sees it."""
    url, sim = twin
    sim.tick = 10
    async with connect(url, KEYS["guardian"]) as g:
        cut = await g.call_tool("isolate_sensor", {"device_ids": ["WAT-04.water_level"], "reason": "test"})
    assert cut.structured_content["status"] == "applied"
    door = guardian_app(sim)
    with serve(door) as g_url:
        await one_round(make_sender(url, g_url), url)
    ids = {e["sensor_id"] for e in door.state.received}
    assert "wl-wat-04" not in ids and "fm-wat-04" in ids and "wl-wat-01" in ids


async def test_a_faked_reading_reaches_the_guardian_unchanged_to_be_judged(twin):
    url, sim = twin
    async with connect(url, KEYS["scenario"]) as scenario:
        r = await scenario.call_tool("run_scenario", {"name": "fake_reading", "params": {
            "device_id": "WAT-04.water_level", "value": 900.0, "delay_ticks": 1, "duration_ticks": 100}})
    assert not r.is_error
    sim.tick = 10
    door = guardian_app(sim)
    with serve(door) as g_url:
        await one_round(make_sender(url, g_url), url)
    faked = {e["sensor_id"]: e for e in door.state.received}
    assert faked["wl-wat-04"]["value"] == {"level_m": 9.0}                   # 900 cm, converted, never clamped
    assert faked["wl-wat-01"]["value"]["level_m"] < 5.0                      # the others are untouched


async def test_a_big_round_is_split_into_batches_of_the_configured_size(twin):
    url, sim = twin
    sim.tick = 10
    door = guardian_app(sim)
    with serve(door) as g_url:
        s = make_sender(url, g_url)
        s.cfg = s.cfg.model_copy(update={"sender": s.cfg.sender.model_copy(update={"batch_max": 10})})
        await one_round(s, url)
    total = CAMERAS + 2 * WATER
    assert s.stats["batches"] == -(-total // 10) and s.stats["envelopes_sent"] == total and s.stats["verdicts"] == {"trusted": total}


# ------------------------------------------------------------------ the loop
async def test_the_loop_reads_converts_and_sends_by_itself(twin):
    url, sim = twin
    sim.tick = 10
    door = guardian_app(sim)
    with serve(door) as g_url:
        s = make_sender(url, g_url, fast=True)
        task = asyncio.create_task(s.run_forever())
        try:
            for _ in range(100):
                if len(door.state.received) >= CAMERAS + 2 * WATER:
                    break
                await asyncio.sleep(0.05)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            await s.close()
    assert len(door.state.received) == CAMERAS + 2 * WATER and s.twin_state == "ok"


async def test_a_different_city_stops_the_sender_before_it_sends_anything(twin):
    url, sim = twin
    sim.tick = 10
    door = guardian_app(sim)
    with serve(door) as g_url:
        s = make_sender(url, g_url, fingerprint="not-the-twins-city")
        await asyncio.wait_for(s.run_forever(), timeout=10)             # ends by itself
    assert s.twin_state.startswith("stopped") and "fingerprint" in s.twin_state
    assert door.state.received == []


async def test_a_twin_that_is_down_is_retried_and_is_not_fatal():
    s = make_sender(f"http://127.0.0.1:{free_port()}", f"http://127.0.0.1:{free_port()}")
    task = asyncio.create_task(s.run_forever())
    await asyncio.sleep(0.4)
    assert not task.done() and s.twin_state.startswith("unreachable or refused")
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def test_a_wrong_relay_key_is_reported_not_crashed_on(twin):
    url, _ = twin
    s = make_sender(url, f"http://127.0.0.1:{free_port()}")
    s._relay_key = "not-a-key-the-twin-knows"
    task = asyncio.create_task(s.run_forever())
    await asyncio.sleep(0.6)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert s.twin_state.startswith("unreachable or refused") and s.stats["envelopes_sent"] == 0


# ------------------------------------------------------------------ secrets
def test_the_relay_secrets_come_from_the_environment_and_other_keys_are_never_loaded(monkeypatch):
    for name in ("TWIN_KEY_RELAY", "TWIN_HMAC_KEY", "TWIN_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TWIN_KEY_RELAY", "relay-secret-1")
    monkeypatch.setenv("TWIN_HMAC_KEY", "hmac-secret-12")
    monkeypatch.setenv("TWIN_API_KEY", "api-secret-123")
    monkeypatch.setenv("TWIN_KEY_GUARDIAN", "the-twins-guardian-key")
    got = load_relay_secrets()
    assert got.relay_key.get_secret_value() == "relay-secret-1" and got.hmac_key.get_secret_value() == "hmac-secret-12"
    assert not hasattr(got, "guardian") and "the-twins-guardian-key" not in repr(got)


def test_missing_or_short_secrets_are_named_and_no_value_is_shown(monkeypatch, tmp_path):
    for name in ("TWIN_KEY_RELAY", "TWIN_HMAC_KEY", "TWIN_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TWIN_HMAC_KEY", "short")
    monkeypatch.setattr("twin.relay.secrets.TWIN_ROOT", tmp_path)
    monkeypatch.setitem(RelaySecrets.model_config, "env_file", tmp_path / "no.env")
    with pytest.raises(ConfigError) as err:
        load_relay_secrets()
    text = str(err.value)
    assert "TWIN_KEY_RELAY" in text and "TWIN_HMAC_KEY" in text and "TWIN_API_KEY" in text and "short" not in text.replace("shortcut", "")


@pytest.mark.parametrize("which", ["TWIN_KEY_RELAY", "TWIN_HMAC_KEY", "TWIN_API_KEY"])
def test_a_secret_that_is_present_but_too_short_is_refused_by_name_alone(monkeypatch, tmp_path, which):
    values = {"TWIN_KEY_RELAY": "relay-secret-1", "TWIN_HMAC_KEY": "hmac-secret-12", "TWIN_API_KEY": "api-secret-123", which: "abc"}
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setitem(RelaySecrets.model_config, "env_file", tmp_path / "no.env")
    with pytest.raises(ConfigError) as err:
        load_relay_secrets()
    named = [n for n in values if n in str(err.value).split("secrets (")[1].split(")")[0] + str(err.value).split("environment or twin/.env: ")[1].split(".")[0]]
    assert named == [which] and "abc" not in str(err.value)


# ------------------------------------------------------------------ the relay's own web app
def test_health_needs_no_key_and_shows_counters_but_never_a_secret(twin):
    url, sim = twin
    sim.tick = 10
    secrets = RelaySecrets(TWIN_KEY_RELAY=RELAY_KEY, TWIN_HMAC_KEY=HMAC, TWIN_API_KEY=API, _env_file=None)
    door = guardian_app(sim)
    with serve(door) as g_url:
        cfg = CFG.model_copy(update={"guardian": GuardianCfg(url=g_url), "twin": TwinCfg(url=url)})
        cfg = cfg.model_copy(update={"sender": cfg.sender.model_copy(update={"poll_seconds": 0.05})})
        with serve(create_relay_app(cfg, secrets)) as relay_url:
            body = {}
            for _ in range(100):
                body = httpx2.get(relay_url + "/health").json()
                if body["sender"]["envelopes_sent"] >= CAMERAS + 2 * WATER:
                    break
                time.sleep(0.05)
    assert body["status"] == "ok" and body["service"] == "twin-relay" and body["guardian_url"] == g_url
    assert body["sender"]["envelopes_sent"] == CAMERAS + 2 * WATER and body["sender"]["verdicts"] == {"trusted": CAMERAS + 2 * WATER}
    text = str(body)
    assert not any(secret in text for secret in (RELAY_KEY, HMAC, API))


def test_health_says_degraded_when_the_twin_cannot_be_reached():
    secrets = RelaySecrets(TWIN_KEY_RELAY=RELAY_KEY, TWIN_HMAC_KEY=HMAC, TWIN_API_KEY=API, _env_file=None)
    cfg = CFG.model_copy(update={"twin": TwinCfg(url=f"http://127.0.0.1:{free_port()}")})
    with serve(create_relay_app(cfg, secrets, start_sender=False)) as relay_url:
        body = httpx2.get(relay_url + "/health").json()
    assert body["status"] == "degraded"


# ------------------------------------------------------------------ the stand-in itself (a test double nobody tests proves nothing)
NOW = __import__("datetime").datetime(2026, 10, 5, 8, 0, 0, tzinfo=__import__("datetime").timezone.utc)


def envelope(seq=1, at=0, reset=False, key=HMAC, **over):
    from twin.relay.envelope import sign
    body = {"contract_version": "1.0", "sensor_id": "wl-wat-04", "sensor_type": "water_level", "zone_id": "zone-07",
            "timestamp": (NOW + timedelta(seconds=at)).strftime("%Y-%m-%dT%H:%M:%SZ"), "sequence_no": seq,
            "value": {"level_m": 1.2}, "sequence_reset": reset}
    body.update(over)
    return {**body, "hmac": sign(body, key)}


@pytest.fixture
def door():
    app = standin_door(API, HMAC, clock=lambda: NOW)
    with serve(app) as url:
        yield app, url


def post(url, body, key=API):
    return httpx2.post(url + "/v1/readings", json=body, headers={"X-API-Key": key} if key else {})


def first(response):
    return response.json()["results"][0]


def test_standin_refuses_a_missing_or_wrong_api_key(door):
    _, url = door
    assert post(url, [envelope()], key=None).status_code == 401 and post(url, [envelope()], key="nope").status_code == 401
    assert post(url, [envelope()]).status_code == 200


def test_standin_takes_at_most_a_thousand_envelopes(door):
    _, url = door
    assert post(url, [envelope(seq=i) for i in range(1, 1001)]).status_code == 200
    assert post(url, [envelope(seq=i) for i in range(1, 1002)]).status_code == 422


@pytest.mark.parametrize("bad,code", [
    ({"contract_version": "2.0"}, "contract_version_mismatch"),
    ({"value": {"level_m": 1.2, "extra": 1}}, "schema_invalid"),
    ({"value": {"level_m": -1.0}}, "schema_invalid"),
    ({"sensor_type": "traffic_camera", "value": {"vehicle_count": 4.5, "avg_speed_kmh": 30.0, "congestion_score": 0.4}}, "schema_invalid"),
    ({"sensor_type": "traffic_camera", "value": {"vehicle_count": 4, "avg_speed_kmh": 30.0, "congestion_score": 1.5}}, "schema_invalid"),
    ({"sensor_type": "air_quality", "value": {"aqi": 5}}, "schema_invalid"),
    ({"timestamp": "yesterday-ish"}, "schema_invalid")])
def test_standin_rejects_what_the_card_says_to_reject(door, bad, code):
    _, url = door
    answer = first(post(url, [envelope(**bad)]))
    assert answer["error"]["error"] == code


def test_standin_marks_a_wrong_signature_untrusted(door):
    _, url = door
    answer = first(post(url, [envelope(key="not-the-shared-secret")]))["verdict"]
    assert answer["status"] == "untrusted" and answer["reasons"] == ["hmac_invalid"] and answer["stand_in"] is True


def test_standin_marks_a_replay_untrusted_and_a_rising_number_trusted(door):
    _, url = door
    assert first(post(url, [envelope(seq=5)]))["verdict"]["status"] == "trusted"
    assert first(post(url, [envelope(seq=5, at=1)]))["verdict"]["reasons"] == ["replay"]
    assert first(post(url, [envelope(seq=4, at=1)]))["verdict"]["reasons"] == ["replay"]
    assert first(post(url, [envelope(seq=6, at=1)]))["verdict"]["status"] == "trusted"


def test_standin_accepts_a_reset_only_with_a_newer_timestamp(door):
    _, url = door
    post(url, [envelope(seq=9, at=10)])
    assert first(post(url, [envelope(seq=1, at=5, reset=True)]))["verdict"]["reasons"] == ["replay"]       # an old reset cannot be replayed
    assert first(post(url, [envelope(seq=1, at=11, reset=True)]))["verdict"]["status"] == "trusted"


def test_standin_enforces_the_thirty_second_window(door):
    _, url = door
    assert first(post(url, [envelope(seq=1, at=29)]))["verdict"]["status"] == "trusted"
    assert first(post(url, [envelope(sensor_id="wl-wat-05", at=31)]))["verdict"]["reasons"] == ["timestamp_out_of_window"]
    assert first(post(url, [envelope(sensor_id="wl-wat-06", at=-31)]))["verdict"]["reasons"] == ["timestamp_out_of_window"]
