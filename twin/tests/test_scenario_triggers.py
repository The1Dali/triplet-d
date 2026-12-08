import importlib.util
import sys
from pathlib import Path

import pytest

_LIB = Path(__file__).resolve().parents[2] / "scenarios" / "twin_trigger_lib.py"
_spec = importlib.util.spec_from_file_location("twin_trigger_lib", _LIB)
lib = importlib.util.module_from_spec(_spec)
sys.modules["twin_trigger_lib"] = lib
_spec.loader.exec_module(lib)


def test_parse_client_output_reads_json_after_status_line():
    out = lib.parse_client_output('is_error: False\n{\n  "status": "started",\n  "tick": 3\n}\n')
    assert out == {"status": "started", "tick": 3}


def test_parse_client_output_rejects_error_flag_and_junk():
    for text in ('is_error: True\n{"error": "nope"}', "is_error: False\nnot json", ""):
        with pytest.raises(lib.TriggerError):
            lib.parse_client_output(text)


@pytest.mark.parametrize("name", ["fake_reading", "stuck_sensor", "replay_exact", "real_jam"])
def test_plan_is_reset_then_the_scenario(name):
    steps = lib.plan(name)
    assert [s["name"] for s in steps] == ["reset", name]
    assert steps[0]["params"] == {}
    assert steps[1]["params"]["delay_ticks"] >= 1


def test_plan_rejects_unknown_name():
    with pytest.raises(lib.TriggerError):
        lib.plan("explode")


def test_end_tick_from_a_fault():
    assert lib.end_tick_of({"faults": [{"end_tick": 40}], "incidents": []}) == 40


def test_end_tick_from_an_incident():
    assert lib.end_tick_of({"faults": [], "incidents": [{"end_tick": 64}]}) == 64


def test_end_tick_missing_is_an_error():
    for reply in ({"faults": [{"end_tick": None}], "incidents": []}, {"faults": [], "incidents": []}, {}):
        with pytest.raises(lib.TriggerError):
            lib.end_tick_of(reply)


def test_next_run_id_counts_up_and_keeps_width():
    assert lib.next_run_id("run-42-001") == "run-42-002"
    assert lib.next_run_id("run-42-009") == "run-42-010"
    assert lib.next_run_id("run-7-999") == "run-7-1000"


def test_next_run_id_rejects_unknown_shape():
    for bad in ("", "run", "run-42-x"):
        with pytest.raises(lib.TriggerError):
            lib.next_run_id(bad)


def test_taken_run_ids_reads_part_files_and_logs(tmp_path):
    parts = tmp_path / "run-logs"
    logs = tmp_path / "logs"
    parts.mkdir()
    logs.mkdir()
    (parts / "run-42-001.twin.jsonl").write_text("{}\n")
    (parts / "run-42-003.twin-private.jsonl").write_text("{}\n")
    (logs / "run-42-002.jsonl").write_text("{}\n")
    (logs / "notes.txt").write_text("x")
    assert lib.taken_run_ids(parts, logs) == {"run-42-001", "run-42-002", "run-42-003"}


def test_taken_run_ids_missing_folders_is_empty(tmp_path):
    assert lib.taken_run_ids(tmp_path / "a", tmp_path / "b") == set()


def test_check_free_refuses_a_taken_id():
    with pytest.raises(lib.TriggerError) as err:
        lib.check_free("run-42-002", {"run-42-002"})
    assert "run-42-002" in str(err.value)


def test_check_free_accepts_a_free_id():
    lib.check_free("run-42-004", {"run-42-002"})


def test_missing_key_is_an_error_and_names_the_variable():
    for env in ({}, {"TWIN_KEY_SCENARIO": ""}):
        with pytest.raises(lib.TriggerError) as err:
            lib.require_key(env)
        assert "TWIN_KEY_SCENARIO" in str(err.value)


def test_key_is_returned_as_is():
    assert lib.require_key({"TWIN_KEY_SCENARIO": "abc"}) == "abc"


def test_plan_mode_prints_steps_and_never_the_key(capsys):
    code = lib.main("real_jam", ["--plan"], {"TWIN_KEY_SCENARIO": "SECRETVALUE"})
    out = capsys.readouterr().out
    assert code == 0
    assert "real_jam" in out and "reset" in out
    assert "SECRETVALUE" not in out
