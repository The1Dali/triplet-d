import pytest
from fastapi.testclient import TestClient
from twin.auth import TOOL_ACCESS, Identity
from twin.relay.app import create_relay_app
from twin.relay.config import load_relay_config
from twin.relay.secrets import RelaySecrets
from twin.relay.twin_reader import TwinError

TOOLS_KEY = "door-test-key-0001"
RELAY_KEY = "relay-test-key-1"

class FakeTwin:
    def __init__(self, reply=None, error=None):
        self.calls = []
        self.reply = reply or {"status": "applied", "changed": ["WAT-01.water_level"]}
        self.error = error
    async def __call__(self, tool, args):
        self.calls.append((tool, args))
        if self.error:
            raise self.error
        return self.reply

def make_client(twin, tools_key=TOOLS_KEY):
    secrets = RelaySecrets(relay_key=RELAY_KEY, hmac_key="hmac-test-key-1", api_key="api-test-key-001", tools_key=tools_key)
    app = create_relay_app(load_relay_config(), secrets, start_sender=False, twin_caller=twin)
    return TestClient(app)

def body(action, sensor="wl-wat-01"):
    return {"call_id": "gcall-1", "actuator_id": sensor, "action": action, "params": {"device_id": sensor},
            "zone_id": "zone-07", "requesting_layer": "guardian", "trust_ref": None,
            "justification": "guardian: zscore_outlier"}

HEAD = {"X-API-Key": TOOLS_KEY}

def test_wrong_key_is_refused():
    twin = FakeTwin()
    r = make_client(twin).post("/tools/isolate_sensor", json=body("isolate_sensor"), headers={"X-API-Key": "nope-nope-nope"})
    assert r.status_code == 401 and twin.calls == []

def test_missing_key_is_refused():
    twin = FakeTwin()
    r = make_client(twin).post("/tools/isolate_sensor", json=body("isolate_sensor"))
    assert r.status_code == 401 and twin.calls == []

def test_door_is_closed_when_no_tools_key_is_set():
    twin = FakeTwin()
    r = make_client(twin, tools_key=None).post("/tools/isolate_sensor", json=body("isolate_sensor"), headers=HEAD)
    assert r.status_code == 503 and twin.calls == []

def test_isolate_reaches_the_twin_with_the_twin_device_id():
    twin = FakeTwin()
    r = make_client(twin).post("/tools/isolate_sensor", json=body("isolate_sensor"), headers=HEAD)
    assert r.status_code == 200 and r.json()["status"] == "ok"
    assert twin.calls == [("isolate_sensor", {"device_ids": ["WAT-01.water_level"], "reason": "guardian: zscore_outlier"})]

def test_quarantine_reaches_the_twin():
    twin = FakeTwin()
    r = make_client(twin).post("/tools/quarantine_device", json=body("quarantine_device"), headers=HEAD)
    assert r.status_code == 200
    assert twin.calls[0][0] == "quarantine_device" and twin.calls[0][1]["device_ids"] == ["WAT-01.water_level"]

def test_clear_quarantine_becomes_release_device_without_reason():
    twin = FakeTwin()
    r = make_client(twin).post("/tools/clear_quarantine", json=body("clear_quarantine"), headers=HEAD)
    assert r.status_code == 200
    assert twin.calls == [("release_device", {"device_ids": ["WAT-01.water_level"]})]

def test_unknown_action_is_404_and_never_reaches_the_twin():
    twin = FakeTwin()
    r = make_client(twin).post("/tools/set_valve_state", json=body("set_valve_state"), headers=HEAD)
    assert r.status_code == 404 and twin.calls == []

def test_unknown_sensor_is_422():
    twin = FakeTwin()
    r = make_client(twin).post("/tools/isolate_sensor", json=body("isolate_sensor", "wl-nope-99"), headers=HEAD)
    assert r.status_code == 422 and twin.calls == []

def test_sensor_of_the_wrong_kind_is_422():
    twin = FakeTwin()
    r = make_client(twin).post("/tools/isolate_sensor", json=body("isolate_sensor", "cam-wat-01"), headers=HEAD)
    assert r.status_code == 422 and twin.calls == []

def test_twin_rejection_is_passed_on_with_http_200():
    twin = FakeTwin(reply={"status": "rejected", "code": "CAP_EXCEEDED"})
    r = make_client(twin).post("/tools/isolate_sensor", json=body("isolate_sensor"), headers=HEAD)
    assert r.status_code == 200 and r.json()["status"] == "rejected" and r.json()["code"] == "CAP_EXCEEDED"

def test_unreachable_twin_is_502():
    r = make_client(FakeTwin(error=TwinError("down"))).post("/tools/isolate_sensor", json=body("isolate_sensor"), headers=HEAD)
    assert r.status_code == 502

def test_no_key_is_ever_echoed():
    client = make_client(FakeTwin())
    for headers in (HEAD, {"X-API-Key": "nope-nope-nope"}):
        text = client.post("/tools/isolate_sensor", json=body("isolate_sensor"), headers=headers).text
        assert TOOLS_KEY not in text and RELAY_KEY not in text

def test_relay_may_call_only_the_three_containment_tools():
    for tool in ("isolate_sensor", "quarantine_device", "release_device"):
        assert Identity.RELAY in TOOL_ACCESS[tool] and Identity.GUARDIAN in TOOL_ACCESS[tool]
        assert Identity.CITY_BRAIN not in TOOL_ACCESS[tool]
    for tool in ("rollback_reading", "get_quarantine_lane", "run_scenario", "list_nodes", "get_city_graph", "get_containment_state"):
        assert Identity.RELAY not in (TOOL_ACCESS[tool] or frozenset())

def test_cam_trf_01_translates_to_all_three_twin_camera_devices():
    twin = FakeTwin()
    client = make_client(twin)
    r = client.post("/tools/isolate_sensor", json=body("isolate_sensor", "cam-trf-01"), headers=HEAD)
    assert r.status_code == 200
    assert twin.calls == [("isolate_sensor", {"device_ids": ["TRF-01.vehicle_count", "TRF-01.avg_speed",
                                                             "TRF-01.congestion_index"],
                                               "reason": "guardian: zscore_outlier"})]
    r = client.post("/tools/clear_quarantine", json=body("clear_quarantine", "cam-trf-01"), headers=HEAD)
    assert r.status_code == 200
    assert twin.calls == [twin.calls[0],
                          ("release_device", {"device_ids": ["TRF-01.vehicle_count", "TRF-01.avg_speed",
                                                             "TRF-01.congestion_index"]})]

def test_wrong_key_wins_over_unknown_action():
    twin = FakeTwin()
    r = make_client(twin).post("/tools/set_valve_state", json=body("set_valve_state"), headers={"X-API-Key": "nope-nope-nope"})
    assert r.status_code == 401 and twin.calls == []

def test_body_that_is_not_json_is_400():
    twin = FakeTwin()
    r = make_client(twin).post("/tools/isolate_sensor", content=b"{not json", headers=HEAD)
    assert r.status_code == 400 and twin.calls == []

def test_body_with_a_non_finite_number_is_400():
    twin = FakeTwin()
    r = make_client(twin).post("/tools/isolate_sensor", content=b'{"actuator_id": "wl-wat-01", "x": NaN}', headers=HEAD)
    assert r.status_code == 400 and twin.calls == []

def test_oversized_body_is_413():
    twin = FakeTwin()
    r = make_client(twin).post("/tools/isolate_sensor", content=b'{"x": "' + b"a" * 70000 + b'"}', headers=HEAD)
    assert r.status_code == 413 and twin.calls == []

def test_empty_tools_key_in_the_environment_means_door_disabled(monkeypatch):
    monkeypatch.setenv("TWIN_KEY_RELAY", "relay-test-key-1")
    monkeypatch.setenv("TWIN_HMAC_KEY", "hmac-test-key-1")
    monkeypatch.setenv("TWIN_API_KEY", "api-test-key-001")
    monkeypatch.setenv("TWIN_TOOLS_API_KEY", "")
    assert RelaySecrets().tools_key is None
