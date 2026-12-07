"""The relay's readings translator (src/twin/relay): our readings -> the Guardian's signed envelopes (Interface Card 1.0).

Anchor: the Guardian's card gives one worked example with a known key and a known signature. If our signing code ever
stops reproducing it, a real Guardian would call every reading `hmac_invalid`.
"""
import json
import logging
import re
from datetime import datetime, timedelta, timezone

import httpx2
import pytest

from twin.relay.city import node_zones
from twin.relay.config import RelayConfig, load_relay_config
from twin.relay.envelope import EnvelopeBuilder, canonical, sign, verify
from twin.settings import ConfigError, load_config

KEY = "relay-test-hmac-key"
CFG = load_relay_config()
ZONES, _FINGERPRINT = node_zones(load_config())


def stamp(tick, ms=71):
    moment = datetime(2026, 10, 5, 8, 0, 0, tzinfo=timezone.utc) + timedelta(seconds=tick)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + f".{ms:03d}Z"


def rd(tick, node, sensor, value, run="run-1", ms=71):
    return {"run_id": run, "reading_id": f"rd{tick}-{node}.{sensor}", "tick": tick, "timestamp": stamp(tick, ms),
            "node_id": node, "device_id": f"{node}.{sensor}", "sensor": sensor, "channel": None, "value": value, "unit": "x",
            "lat": 35.0, "lon": 9.0}


def traffic(tick, node="TRF-01", count=41.6, speed=35.6, congestion=37.5, **kw):
    return [rd(tick, node, "vehicle_count", count, **kw), rd(tick, node, "avg_speed", speed, **kw),
            rd(tick, node, "congestion_index", congestion, **kw)]


def water(tick, node="WAT-04", level=120.0, flow=2500.0, **kw):
    return [rd(tick, node, "water_level", level, **kw), rd(tick, node, "flow_rate", flow, **kw)]


EVERY_TICK = CFG.model_copy(update={"intervals_seconds": {"traffic_camera": 1, "water_level": 1, "flow_meter": 1}})


def builder(cfg=EVERY_TICK):
    """Most tests look at one tick at a time, so they send on every tick. The real intervals have their own tests."""
    return EnvelopeBuilder(cfg, KEY)


# ------------------------------------------------------------------ the signature
CARD_BODY = {"contract_version": "1.0", "sensor_id": "wl-port-03", "sensor_type": "water_level", "zone_id": "zone-07",
             "timestamp": "2026-11-02T14:03:18Z", "sequence_no": 4821, "value": {"level_m": 1.8}, "sequence_reset": False}
CARD_CANONICAL = ('{"contract_version":"1.0","sensor_id":"wl-port-03","sensor_type":"water_level","sequence_no":4821,'
                  '"sequence_reset":false,"timestamp":"2026-11-02T14:03:18Z","value":{"level_m":1.8},"zone_id":"zone-07"}')
CARD_HMAC = "30d230a2d99a160d20260477e151fa91c58e98d6d76875d0d7fffcdc1195911a"


def test_our_signature_reproduces_the_worked_example_in_the_guardians_card():
    assert canonical(CARD_BODY) == CARD_CANONICAL
    assert sign(CARD_BODY, "example-twin-key") == CARD_HMAC
    assert verify({**CARD_BODY, "hmac": CARD_HMAC}, "example-twin-key")


def test_a_changed_value_a_wrong_key_or_a_missing_signature_fail_verification():
    good = {**CARD_BODY, "hmac": CARD_HMAC}
    assert not verify({**good, "value": {"level_m": 1.9}}, "example-twin-key")
    assert not verify(good, "another-key")
    assert not verify(CARD_BODY, "example-twin-key")


def test_the_relay_refuses_to_start_without_the_shared_key():
    with pytest.raises(ValueError, match="TWIN_HMAC_KEY"):
        EnvelopeBuilder(CFG, "")


# ------------------------------------------------------------------ what is converted, and how
def test_a_traffic_node_becomes_one_camera_envelope_with_converted_values():
    [env] = builder().build(traffic(7), ZONES)
    assert env["sensor_id"] == "cam-trf-01" and env["sensor_type"] == "traffic_camera"
    assert env["value"] == {"vehicle_count": 42, "avg_speed_kmh": 35.6, "congestion_score": 0.375}
    assert isinstance(env["value"]["vehicle_count"], int)
    assert env["zone_id"] == CFG.zones[ZONES["TRF-01"]] and env["contract_version"] == "1.0"
    assert verify(env, KEY)


def test_a_water_node_becomes_a_level_envelope_in_metres_and_a_flow_envelope_in_cubic_metres_per_second():
    envs = {e["sensor_type"]: e for e in builder().build(water(3), ZONES)}
    assert set(envs) == {"water_level", "flow_meter"}
    assert envs["water_level"]["value"] == {"level_m": 1.2} and envs["water_level"]["sensor_id"] == "wl-wat-04"
    assert envs["flow_meter"]["value"] == {"flow_rate_m3s": 2.5} and envs["flow_meter"]["sensor_id"] == "fm-wat-04"
    assert envs["water_level"]["zone_id"] == envs["flow_meter"]["zone_id"] == "zone-07"        # WAT-04 is in the port


def test_a_shared_node_sends_only_what_converts_cleanly():
    readings = water(1, "SH-03") + [rd(1, "SH-03", "load_kw", 55.0), rd(1, "SH-03", "voltage_v", 230.0)]
    assert {e["sensor_type"] for e in builder().build(readings, ZONES)} == {"water_level", "flow_meter"}


def test_air_quality_power_and_emergency_readings_are_not_sent():
    readings = ([rd(1, "AIR-01", s, 5.0) for s in ("pm25", "co_ppm", "temperature_c")] + [rd(1, "PWR-01", "load_kw", 5.0), rd(1, "PWR-01", "voltage_v", 230.0)]
                + [rd(1, "EMG-01", "emergency_calls", 2.0), rd(1, "EMG-05", "units_free", 3.0)])
    b = builder()
    assert b.build(readings, ZONES) == []
    assert b.skipped == {"no_value": 0, "unmapped_zone": 0, "already_sent": 0}      # not sent on purpose is not a skip


def test_no_value_means_no_envelope_and_never_a_made_up_number():
    b = builder()
    envs = b.build(water(1, level=None) + traffic(1, speed=None), ZONES)
    assert [e["sensor_type"] for e in envs] == ["flow_meter"]                      # the flow still goes, the level and the camera do not
    assert b.skipped["no_value"] == 2


def test_reported_values_are_passed_on_unchanged_even_when_absurd():
    """A faked reading must reach the Guardian so he can judge it. The relay never clamps."""
    envs = builder().build(traffic(1, speed=999.0, congestion=250.0) + water(1, level=5000.0), ZONES)
    by = {e["sensor_type"]: e["value"] for e in envs}
    assert by["traffic_camera"]["avg_speed_kmh"] == 999.0 and by["traffic_camera"]["congestion_score"] == 2.5
    assert by["water_level"] == {"level_m": 50.0}


def test_numbers_are_written_in_plain_decimal_notation_and_survive_a_json_round_trip():
    envs = builder().build(traffic(1, speed=0.00001234, count=0.2, congestion=0.0001) + water(1, level=0.00004, flow=0.00002), ZONES)
    assert envs
    for e in envs:
        assert not re.search(r"\d[eE][-+]?\d", canonical({k: v for k, v in e.items() if k != "hmac"})), "a number with an exponent"
        assert verify(json.loads(json.dumps(e)), KEY)              # what the Guardian reads back from the wire still checks


def test_the_timestamp_is_cut_to_whole_seconds_never_rounded_up():
    [env] = builder().build(traffic(7, ms=999), ZONES)
    assert env["timestamp"] == "2026-10-05T08:00:07Z"


def test_the_newest_of_the_readings_used_sets_the_timestamp():
    readings = traffic(7)
    readings[1]["timestamp"] = "2026-10-05T08:00:08.020Z"
    [env] = builder().build(readings, ZONES)
    assert env["timestamp"] == "2026-10-05T08:00:08Z"


# ------------------------------------------------------------------ sequence numbers (the Guardian's replay rule)
def test_sequence_numbers_count_up_per_sensor_and_only_the_first_is_a_reset():
    b = builder()
    seq = [(e["sequence_no"], e["sequence_reset"]) for t in (1, 2, 3) for e in b.build(traffic(t), ZONES)]
    assert seq == [(1, True), (2, False), (3, False)]


def test_every_sensor_counts_on_its_own():
    b = builder()
    b.build(traffic(1) + water(1), ZONES)
    envs = {e["sensor_id"]: e for e in b.build(traffic(2) + water(2, "WAT-01"), ZONES)}
    assert envs["cam-trf-01"]["sequence_no"] == 2 and envs["wl-wat-01"]["sequence_no"] == 1 and envs["wl-wat-01"]["sequence_reset"] is True


def test_a_tick_that_was_already_sent_is_not_sent_again():
    b = builder()
    assert len(b.build(traffic(5), ZONES)) == 1
    assert b.build(traffic(5), ZONES) == [] and b.skipped["already_sent"] == 1
    assert b.build(traffic(6), ZONES)[0]["sequence_no"] == 2


def test_a_restarted_relay_starts_again_with_a_reset_flag():
    first, second = builder(), builder()
    assert first.build(traffic(1), ZONES)[0]["sequence_reset"] is True
    assert second.build(traffic(9), ZONES)[0]["sequence_no"] == 1 and second.build(traffic(10), ZONES)[0]["sequence_reset"] is False


def test_a_new_twin_run_keeps_counting_up_and_flags_a_reset():
    b = builder()
    b.build(traffic(1, run="run-1"), ZONES)
    b.build(traffic(2, run="run-1"), ZONES)
    [env] = b.build(traffic(0, run="run-2"), ZONES)                 # the Twin restarted: tick 0 again
    assert env["sequence_no"] == 3 and env["sequence_reset"] is True
    assert b.build(traffic(1, run="run-2"), ZONES)[0]["sequence_reset"] is False


def test_a_twin_restart_with_the_same_run_id_is_not_mistaken_for_old_ticks():
    """The Twin keeps its run id after a restart but starts at tick 0 again. Dropping everything until the tick
    passed its old high mark would silence the relay for minutes."""
    b = builder()
    for t in (100, 101):
        b.build(traffic(t), ZONES)
    [env] = b.build(traffic(0), ZONES)                              # same run id, tick 0
    assert env["sequence_no"] == 3 and env["sequence_reset"] is True
    assert b.build(traffic(1), ZONES)[0]["sequence_reset"] is False


# ------------------------------------------------------------------ the Guardian's intervals
def test_each_sensor_is_sent_at_its_own_interval():
    """Cameras every 10 s, water level and flow every 5 s (his card). Quicker would look like a flood to him."""
    b = builder(CFG)
    sent = {t: sorted(e["sensor_type"] for e in b.build(traffic(t) + water(t), ZONES)) for t in range(0, 11)}
    assert sent[0] == ["flow_meter", "traffic_camera", "water_level"]
    assert [t for t, kinds in sent.items() if "water_level" in kinds] == [0, 5, 10]
    assert [t for t, kinds in sent.items() if "flow_meter" in kinds] == [0, 5, 10]
    assert [t for t, kinds in sent.items() if "traffic_camera" in kinds] == [0, 10]


def test_the_interval_is_in_seconds_of_twin_time_so_a_longer_tick_needs_fewer_ticks():
    b = builder(CFG)
    sent = [t for t in range(0, 9) if b.build(water(t), ZONES, tick_seconds=2.0)]       # 5 s at 2 s per tick: every 3rd tick
    assert sent == [0, 3, 6]


def test_a_tick_that_is_not_due_does_not_count_as_a_skip():
    b = builder(CFG)
    for t in range(0, 4):
        b.build(water(t), ZONES)
    assert b.skipped == {"no_value": 0, "unmapped_zone": 0, "already_sent": 0}


# ------------------------------------------------------------------ zones
def test_an_unmapped_zone_is_skipped_and_named_once_in_the_log(caplog):
    caplog.set_level(logging.WARNING, logger="twin.relay")
    b = builder()
    nodes = {**ZONES, "TRF-01": "atlantis"}
    assert b.build(traffic(1), nodes) == [] and b.build(traffic(2), nodes) == []
    assert b.skipped["unmapped_zone"] == 2
    warned = [r.getMessage() for r in caplog.records if "atlantis" in r.getMessage()]
    assert len(warned) == 1 and "config/relay.yaml" in warned[0]


def test_a_node_the_table_does_not_know_is_skipped_too():
    b = builder()
    assert b.build(traffic(1, node="TRF-99"), ZONES) == [] and b.skipped["unmapped_zone"] == 1


# ------------------------------------------------------------------ the settings file
def test_every_zone_of_our_city_has_a_guardian_zone():
    assert set(ZONES.values()) <= set(CFG.zones), f"not mapped: {sorted(set(ZONES.values()) - set(CFG.zones))}"


def test_the_guardians_address_is_a_setting_not_code():
    assert CFG.guardian.url.startswith("http") and CFG.guardian.contract_version == "1.0"
    import pathlib
    src = "".join(p.read_text(encoding="utf-8") for p in pathlib.Path(__file__).resolve().parents[1].joinpath("src/twin/relay").glob("*.py"))
    assert "127.0.0.1" not in src and "localhost" not in src


def good(**over):
    raw = {"guardian": {"url": "http://g:1"}, "twin": {"url": "http://t:1"}, "server": {"host": "h", "port": 9}, "zones": {"port": "zone-07"},
           "intervals_seconds": {"traffic_camera": 10, "water_level": 5, "flow_meter": 5},
           "sensor_ids": {"traffic_camera": "c-{node}", "water_level": "w-{node}", "flow_meter": "f-{node}"}}
    raw.update(over)
    return raw


@pytest.mark.parametrize("bad", [
    {"sensor_ids": {"traffic_camera": "c", "water_level": "w-{node}", "flow_meter": "f-{node}"}},           # no {node}: all nodes one id
    {"sensor_ids": {"traffic_camera": "c-{node}", "water_level": "w-{node}"}},                             # a kind is missing
    {"sensor_ids": {"traffic_camera": "c-{node}", "water_level": "w-{node}", "flow_meter": "f-{node}", "x": "{node}"}},
    {"zones": {}}, {"extra_line": 1}, {"server": {"host": "h"}},
    {"intervals_seconds": {"traffic_camera": 10, "water_level": 5}},                                       # a kind is missing
    {"intervals_seconds": {"traffic_camera": 10, "water_level": 0, "flow_meter": 5}},                      # an interval of 0
    {"sender": {"batch_max": 5000}}, {"server": {"port": 0}}])
def test_a_wrong_settings_file_is_refused(bad):
    RelayConfig.model_validate(good())
    with pytest.raises(Exception):
        RelayConfig.model_validate(good(**bad))


def test_the_settings_file_can_be_pointed_elsewhere_and_a_missing_one_says_so(tmp_path, monkeypatch):
    (tmp_path / "r.yaml").write_text("guardian: {url: 'http://other:9'}\ntwin: {url: 'http://t:1'}\nserver: {host: h, port: 9}\nzones: {port: zone-07}\n"
                                     "intervals_seconds: {traffic_camera: 10, water_level: 5, flow_meter: 5}\n"
                                     "sensor_ids: {traffic_camera: 'c-{node}', water_level: 'w-{node}', flow_meter: 'f-{node}'}\n", encoding="utf-8")
    monkeypatch.setenv("TWIN_RELAY_CONFIG", str(tmp_path / "r.yaml"))
    assert load_relay_config().guardian.url == "http://other:9"
    monkeypatch.setenv("TWIN_RELAY_CONFIG", str(tmp_path / "missing.yaml"))
    with pytest.raises(ConfigError, match="not found"):
        load_relay_config()


# ------------------------------------------------------------------ the city check
def test_the_relays_city_is_the_twins_city(base_url):
    """Same seed, same fingerprint as the running Twin reports. If this ever differs, every zone sent would be a guess."""
    assert httpx2.get(base_url + "/health").json()["city_fingerprint"] == _FINGERPRINT
    assert ZONES["TRF-01"] == "industrial" and ZONES["WAT-04"] == "port"


def test_a_different_seed_gives_a_different_city_fingerprint():
    cfg = load_config()
    cfg.seed = cfg.seed + 1
    assert node_zones(cfg)[1] != _FINGERPRINT
