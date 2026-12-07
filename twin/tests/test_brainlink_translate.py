"""The Brain link's translator and config (src/twin/brainlink): our readings and city -> the Brain.

Body fields and names come from the Brain's Interface Card R1. The city is learned by the Brain
from twin/meta, so every id we make must match its id rule.
"""
import pytest

from twin.brainlink import translate
from twin.brainlink.config import ID_PATTERN, load_brainlink_config, load_key
from twin.brainlink.translate import ActuatorFact, SensorFact, brain_id, city_message, reading_message
from twin.settings import ConfigError

CFG = load_brainlink_config()
TIMESTAMP = "2026-11-14T10:22:03.120Z"


def reading(sensor="water_level", value=180.0, node="WAT-02", unit="cm", **extra):
    return {"reading_id": f"rd-{node}.{sensor}", "timestamp": TIMESTAMP, "node_id": node,
            "sensor": sensor, "channel": None, "value": value, "unit": unit, **extra}


# ------------------------------------------------------------------ names
def test_brain_id_examples_follow_the_brains_id_rule():
    assert brain_id("WAT-02.water_level") == "wat-02-water-level"
    assert brain_id("  Port / Zone  ") == "port-zone"
    assert brain_id("a__b") == "a-b"
    assert brain_id("old_town") == "old-town"


def test_every_id_brain_id_makes_matches_the_brains_pattern():
    for text in ("WAT-02.water_level", "  Port / Zone  ", "a__b", "NODE 1", "old_town"):
        assert ID_PATTERN.fullmatch(brain_id(text)), text


# ------------------------------------------------------------------ readings
def test_180_cm_of_water_becomes_1_8_m_and_the_brains_topic():
    translate.reset_skipped()
    topic, body = reading_message(reading(value=180.0), "port", CFG, 3, "twin-000182")
    assert topic == "city/port/sensor/water_level/wat-02-water-level"
    assert body == {
        "id": "twin-000182",
        "timestamp": TIMESTAMP,
        "source": "twin",
        "correlation_id": "rd-WAT-02.water_level",
        "seq": 3,
        "sensor_id": "wat-02-water-level",
        "zone_id": "port",
        "type": "water_level",
        "value": 1.8,
        "unit": "m",
        "origin": "simulated",
    }
    assert not translate.SKIPPED


def test_a_traffic_sensor_keeps_its_scale_and_uses_the_brains_type():
    topic, body = reading_message(reading("avg_speed", 35.6, node="TRF-01", unit="km/h"),
                                  "old_town", CFG, 9, "twin-9")
    assert topic == "city/old-town/sensor/traffic_speed/trf-01-avg-speed"
    assert body["type"] == "traffic_speed"
    assert body["unit"] == "km/h"
    assert body["value"] == 35.6
    assert ID_PATTERN.fullmatch(body["sensor_id"])


def test_congestion_index_becomes_traffic_density_on_the_brains_topic():
    translate.reset_skipped()
    topic, body = reading_message(reading("congestion_index", 47.3, node="TRF-01", unit="percent"),
                                  "centre", CFG, 4, "twin-4")
    assert topic == "city/centre/sensor/traffic_density/trf-01-congestion-index"
    assert body["type"] == "traffic_density"
    assert body["value"] == 47.3
    assert body["unit"] == "percent"
    assert not translate.SKIPPED


def test_zero_is_a_real_value_not_a_null():
    topic, body = reading_message(reading("vehicle_count", 0, node="TRF-01", unit="cars/min"),
                                  "centre", CFG, 1, "twin-1")
    assert topic is not None and body["value"] == 0.0


def test_null_value_is_skipped_and_counted():
    translate.reset_skipped()
    assert reading_message(reading(value=None), "port", CFG, 1, "twin-1") is None
    assert translate.SKIPPED["no_value"] == 1


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), True, False])
def test_a_non_finite_or_bool_value_is_skipped_and_counted(value):
    translate.reset_skipped()
    assert reading_message(reading(value=value), "port", CFG, 1, "twin-1") is None
    assert translate.SKIPPED["not_finite"] == 1


def test_a_channel_value_is_skipped_and_counted():
    translate.reset_skipped()
    assert reading_message(reading(channel="lane-1"), "port", CFG, 1, "twin-1") is None
    assert translate.SKIPPED["channel"] == 1


def test_an_unknown_sensor_is_skipped_and_counted():
    translate.reset_skipped()
    assert reading_message(reading("rainfall", 1.0, unit="mm"), "port", CFG, 1, "twin-1") is None
    assert translate.SKIPPED["unknown_sensor"] == 1


def test_a_sensor_name_not_in_the_table_is_still_skipped_and_counted():
    translate.reset_skipped()
    assert reading_message(reading("vibration", 1.0, unit="mm/s"), "port", CFG, 1, "twin-1") is None
    assert translate.SKIPPED["unknown_sensor"] == 1


def test_an_unknown_zone_is_skipped_and_counted():
    translate.reset_skipped()
    assert reading_message(reading(), "moon", CFG, 1, "twin-1") is None
    assert translate.SKIPPED["unknown_zone"] == 1


# ------------------------------------------------------------------ city meta
def test_city_message_declares_zones_and_sensors_but_no_actuators_by_default():
    body = city_message({"port": "Port", "old_town": "Old Town"},
                        [SensorFact("WAT-02", "port", "water_level"),
                         SensorFact("TRF-01", "old_town", "avg_speed")],
                        [ActuatorFact("WAT-02", "port", ["set_valve_position"])],
                        CFG, "twin-000004", TIMESTAMP)
    assert body["id"] == "twin-000004"
    assert body["timestamp"] == TIMESTAMP
    assert body["source"] == "twin"
    assert body["zones"] == [
        {"zone_id": "port", "name": "Port", "type": "port", "exposure": "high"},
        {"zone_id": "old-town", "name": "Old Town", "type": "commercial", "exposure": "medium"},
    ]
    assert body["sensors"] == [
        {"sensor_id": "wat-02-water-level", "zone_id": "port", "type": "water_level",
         "unit": "m", "min": 0.0, "max": 5.0, "alert": 1.3},
        {"sensor_id": "trf-01-avg-speed", "zone_id": "old-town", "type": "traffic_speed",
         "unit": "km/h", "min": 0.0, "max": 200.0},
    ]
    assert body["units"] == []
    assert "actuators" not in body


def test_city_message_declares_congestion_index_as_traffic_density_with_the_jam_alert():
    body = city_message(["centre"], [SensorFact("TRF-01", "centre", "congestion_index")],
                        [], CFG, "twin-000007", TIMESTAMP)
    assert body["sensors"] == [{
        "sensor_id": "trf-01-congestion-index",
        "zone_id": "centre",
        "type": "traffic_density",
        "unit": "percent",
        "min": 0.0,
        "max": 100.0,
        "alert": 80.0,
    }]


def test_city_message_announces_a_valve_only_when_actuators_are_switched_on():
    cfg = CFG.model_copy(update={"include_actuators": True})
    body = city_message(["port"],
                        [SensorFact("WAT-02", "port", "water_level")],
                        [ActuatorFact("WAT-02", "port", {"set_valve_position"}),
                         ActuatorFact("TRF-01", "port", ["set_signal_plan"])],
                        cfg, "twin-000005", TIMESTAMP)
    assert body["actuators"] == [{
        "actuator_id": "wat-02", "type": "valve", "zone_id": "port",
        "controls": ["port"], "actions": ["open", "close"],
    }]
    assert body["zones"][0]["name"] == "port"          # a plain list of zone names still works


def test_city_message_skips_facts_we_cannot_announce():
    body = city_message(["moon"], [SensorFact("WAT-02", "port", "rainfall"),
                                   SensorFact("WAT-02", "moon", "water_level")],
                        [], CFG, "twin-000006", TIMESTAMP)
    assert body["zones"] == [] and body["sensors"] == []


# ------------------------------------------------------------------ config
def test_the_provisional_city_and_sensor_table_load():
    assert set(CFG.zones) == {"port", "old_town", "centre", "industrial", "north_hills", "university"}
    assert CFG.zones["old_town"].id == "old-town"
    assert CFG.sensors["water_level"].scale == 0.01
    assert CFG.sensors["water_level"].alert == 1.3
    assert CFG.sensors["avg_speed"].type == "traffic_speed"
    assert CFG.include_actuators is False
    assert CFG.keys.twin_brain.endswith("twin-brain.key")


def test_load_key_reads_the_stripped_utf8_text_like_the_brain(tmp_path):
    key_file = tmp_path / "twin-brain.key"
    key_file.write_text("  0123456789abcdef\n", encoding="utf-8")
    assert load_key(key_file) == b"0123456789abcdef"


def test_a_missing_or_empty_key_file_is_a_clear_error_without_the_key(tmp_path):
    with pytest.raises(ConfigError) as missing:
        load_key(tmp_path / "missing.key")
    assert "not found" in str(missing.value)

    empty = tmp_path / "empty.key"
    empty.write_text(" \n\t", encoding="utf-8")
    with pytest.raises(ConfigError) as blank:
        load_key(empty)
    assert "empty" in str(blank.value)
