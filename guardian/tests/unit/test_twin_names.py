from __future__ import annotations

import pytest

from guardian.adapters.twin_names import TwinNameAdapter, TwinNameError
from guardian.config import Settings, load_config
from tests.conftest import CONFIG_DIR


@pytest.fixture
def adapter() -> TwinNameAdapter:
    names = load_config(CONFIG_DIR, Settings(_env_file=None)).twin_names
    return TwinNameAdapter(names)


@pytest.mark.parametrize(("device_id", "expected"), [
    ("TRF-01.avg_speed", "cam-trf-01"),
    ("WAT-01.water_level", "wl-wat-01"),
    ("WAT-01.flow_rate", "fm-wat-01"),
])
def test_guardian_sensor_id_uses_twin_device_names(
    adapter: TwinNameAdapter, device_id: str, expected: str,
) -> None:
    assert adapter.guardian_sensor_id(device_id) == expected


def test_signal_priority_maps_to_twin_actuate_names(adapter: TwinNameAdapter) -> None:
    request = adapter.actuator_request("trf-01-signal", "priority")

    assert request.action == "set_signal_plan"
    assert request.targets == ("TRF-01",)
    assert request.params == {"plan": "favor_main_road"}
    assert request.preview_required is False


def test_valve_open_maps_fraction_to_twin_percentage(adapter: TwinNameAdapter) -> None:
    request = adapter.actuator_request("wat-01-valve", "open", {"opening": 0.25})

    assert request.action == "set_valve_position"
    assert request.targets == ("WAT-01",)
    assert request.params == {"position": 25.0}
    assert request.preview_required is True


def test_grid_shed_maps_to_twin_open_state(adapter: TwinNameAdapter) -> None:
    request = adapter.actuator_request("pwr-01-grid", "shed")

    assert request.action == "set_grid_switch"
    assert request.targets == ("PWR-01",)
    assert request.params == {"state": "open"}
    assert request.preview_required is True


@pytest.mark.parametrize(("device_id", "expected"), [
    ("PWR-01.load_kw", "unmapped Twin sensor"),
    ("invalid", "unmapped Twin sensor"),
])
def test_unmapped_sensor_names_fail_clearly(
    adapter: TwinNameAdapter, device_id: str, expected: str,
) -> None:
    with pytest.raises(TwinNameError, match=expected):
        adapter.guardian_sensor_id(device_id)


def test_unknown_actuator_action_fails_clearly(adapter: TwinNameAdapter) -> None:
    with pytest.raises(TwinNameError, match="not mapped"):
        adapter.actuator_request("trf-01-signal", "all_red")


def test_dispatch_units_require_a_separate_twin_city_mapping(adapter: TwinNameAdapter) -> None:
    with pytest.raises(TwinNameError, match="dispatch-unit targets"):
        adapter.actuator_request("unit-police-01", "dispatch", {"zone_id": "industrial"})


@pytest.mark.parametrize("opening", [-0.1, 1.1, True, "0.5"])
def test_invalid_valve_opening_fails_clearly(adapter: TwinNameAdapter, opening: object) -> None:
    with pytest.raises(TwinNameError, match="opening must be"):
        adapter.actuator_request("wat-01-valve", "open", {"opening": opening})
