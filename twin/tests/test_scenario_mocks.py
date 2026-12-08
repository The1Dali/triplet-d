import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"
_LIB = SCENARIOS / "twin_mock_lib.py"
_spec = importlib.util.spec_from_file_location("twin_mock_lib", _LIB)
mock = importlib.util.module_from_spec(_spec)
sys.modules["twin_mock_lib"] = mock
_spec.loader.exec_module(mock)


def test_every_preset_has_a_known_flag_and_mode():
    assert set(mock.PRESETS) == {"real_jam_approved", "fake_reading_refused", "guardian_silent"}
    for name, preset in mock.PRESETS.items():
        assert preset["flag"] in {"--fake-jam", "--real-jam"}, name
        assert preset["mode"] in {"approve", "refuse", "slow", "silent"}, name
        assert preset["expect_outcome"] in {"committed", "not_sent"}, name
        assert preset["timeout"] is None or preset["timeout"] > 0, name


def test_build_command_for_every_preset():
    for name, preset in mock.PRESETS.items():
        command = mock.build_command(name)
        assert command[0] == sys.executable
        assert command[1] == "mocks/mock_brain.py"
        assert command[2] == "incident"
        assert preset["flag"] in command
        mode_index = command.index("--guardian-mode")
        assert command[mode_index + 1] == preset["mode"]
        assert ("--guardian-timeout" in command) is (name == "guardian_silent")
        if preset["timeout"] is not None:
            timeout_index = command.index("--guardian-timeout")
            assert command[timeout_index + 1] == str(preset["timeout"])
        assert "--no-log" not in command
        assert "--log-dir" not in command
        assert mock.build_command(preset) == command


def test_layers_in_log_reads_only_json_objects(tmp_path):
    log_path = tmp_path / "run-42-001.jsonl"
    log_path.write_text(
        json.dumps({"layer": "twin"}) + "\n"
        + json.dumps({"layer": "guardian"}) + "\n"
        + "this line is not JSON\n"
        + json.dumps({"layer": "brain"}) + "\n",
        encoding="utf-8",
    )
    assert mock.layers_in_log(log_path) == {"twin", "guardian", "brain"}


def test_merge_run_log_with_parts_passes_brain_and_guardian_and_never_private(tmp_path, monkeypatch):
    parts = tmp_path / "run-logs"
    logs = tmp_path / "logs"
    parts.mkdir()
    logs.mkdir()
    (parts / "run-42-009.brain.jsonl").write_text("{}\n", encoding="utf-8")
    (parts / "run-42-009.guardian.jsonl").write_text("{}\n", encoding="utf-8")
    (parts / "run-42-009.twin-private.jsonl").write_text("PRIVATE\n", encoding="utf-8")
    merged = logs / "run-42-009.jsonl"
    seen = {}

    def fake_run(command, cwd=None, capture_output=False, text=False, timeout=None):
        seen["command"] = command
        seen["cwd"] = cwd
        seen["timeout"] = timeout
        merged.write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(mock.subprocess, "run", fake_run)
    monkeypatch.setattr(mock.twin_trigger_lib, "_twin_dir", lambda: tmp_path)
    monkeypatch.setattr(mock.twin_trigger_lib, "_repo_root", lambda: tmp_path)

    path, names = mock.merge_run_log_with_parts("run-42-009")

    command = seen["command"]
    assert str(parts / "run-42-009.brain.jsonl") in command
    assert str(parts / "run-42-009.guardian.jsonl") in command
    assert "private" not in " ".join(command)
    assert names == ["run-42-009.brain.jsonl", "run-42-009.guardian.jsonl"]
    assert path == merged
    assert seen["timeout"] == mock.twin_trigger_lib.LOGMERGE_TIMEOUT


def test_merge_run_log_with_parts_uses_only_the_part_that_exists(tmp_path, monkeypatch):
    parts = tmp_path / "run-logs"
    logs = tmp_path / "logs"
    parts.mkdir()
    logs.mkdir()
    (parts / "run-42-010.brain.jsonl").write_text("{}\n", encoding="utf-8")
    merged = logs / "run-42-010.jsonl"
    seen = {}

    def fake_run(command, cwd=None, capture_output=False, text=False, timeout=None):
        seen["command"] = command
        merged.write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(mock.subprocess, "run", fake_run)
    monkeypatch.setattr(mock.twin_trigger_lib, "_twin_dir", lambda: tmp_path)
    monkeypatch.setattr(mock.twin_trigger_lib, "_repo_root", lambda: tmp_path)

    path, names = mock.merge_run_log_with_parts("run-42-010")

    command = seen["command"]
    assert names == ["run-42-010.brain.jsonl"]
    parts_index = command.index("--parts")
    assert command[parts_index + 1:] == [str(parts / "run-42-010.brain.jsonl")]
    assert path == merged


@pytest.mark.parametrize("name,expected", [
    ("real_jam_approved", {"twin", "guardian", "brain"}),
    ("fake_reading_refused", {"twin", "guardian", "brain"}),
    ("guardian_silent", {"twin", "brain"}),
])
def test_wanted_layers_follow_each_scenario(name, expected):
    assert mock.wanted_layers(name) == expected
    assert mock.wanted_layers(mock.PRESETS[name]) == expected
    if name == "guardian_silent":
        assert "guardian" not in mock.wanted_layers(name)


def test_check_outcome_matches_each_preset_and_rejects_wrong_answers():
    for name, preset in mock.PRESETS.items():
        good = {"outcome": preset["expect_outcome"]}
        if preset["expect_reason"] is not None:
            good["reason"] = preset["expect_reason"]
        assert mock.check_outcome(name, good) is None

    wrong_reason = mock.check_outcome(
        "fake_reading_refused", {"outcome": "not_sent", "reason": "GUARDIAN_TIMEOUT"}
    )
    assert isinstance(wrong_reason, str) and "GUARDIAN_REFUSED" in wrong_reason

    wrong_outcome = mock.check_outcome("real_jam_approved", {"outcome": "not_sent", "reason": None})
    assert isinstance(wrong_outcome, str) and "committed" in wrong_outcome

    complaint = mock.check_outcome(
        "real_jam_approved",
        {"outcome": "not_sent", "reason": "GUARDIAN_REFUSED",
         "evidence": ["secret-evidence"], "token": "secret-token"},
    )
    assert "secret-evidence" not in complaint
    assert "secret-token" not in complaint


@pytest.mark.parametrize("script,name", [
    ("twin_mock_real_jam_approved.py", "real_jam_approved"),
    ("twin_mock_fake_reading_refused.py", "fake_reading_refused"),
    ("twin_mock_guardian_silent.py", "guardian_silent"),
])
def test_plan_mode_needs_no_key_and_no_twin(script, name):
    done = subprocess.run(
        [sys.executable, str(SCENARIOS / script), "--plan"],
        capture_output=True, text=True, timeout=30, env={},
    )
    assert done.returncode == 0
    assert name in done.stdout


def test_missing_key_exits_two_and_names_the_variable():
    env = {k: v for k, v in os.environ.items() if k != "TWIN_KEY_SCENARIO"}
    done = subprocess.run(
        [sys.executable, str(SCENARIOS / "twin_mock_real_jam_approved.py")],
        capture_output=True, text=True, timeout=30, env=env,
    )
    assert done.returncode == 2
    output = done.stdout + done.stderr
    assert "TWIN_KEY_SCENARIO" in output

    hidden = mock._last_stderr_line("ERROR: key SECRETVALUE failed", {"TWIN_KEY_SCENARIO": "SECRETVALUE"})
    assert "SECRETVALUE" not in hidden
    assert "<hidden>" in hidden
