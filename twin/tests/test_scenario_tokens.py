import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

_LIB = Path(__file__).resolve().parents[2] / "scenarios" / "twin_trigger_lib.py"
_spec = importlib.util.spec_from_file_location("twin_trigger_lib", _LIB)
lib = importlib.util.module_from_spec(_spec)
sys.modules["twin_trigger_lib"] = lib
_spec.loader.exec_module(lib)

_SCRIPTS = Path(__file__).resolve().parents[2] / "scenarios"

# One action event copied from twin/run-logs/run-42-001.twin.jsonl: a rejected reuse.
REAL_REUSED_LINE = (
    '{"run_id":"run-42-001","event_id":"twin-000217","timestamp":"2026-10-05T08:00:54.000Z",'
    '"tick":54,"wall":"2026-12-08T12:50:36.409Z","layer":"twin","event_type":"action",'
    '"caused_by":[],"data":{"caller":"city_brain","action":"set_signal_plan","targets":["TRF-01"],'
    '"params":{"plan":"normal"},"idempotency_key":"probe-reuse-b","status":"rejected",'
    '"action_id":null,"code":"TOKEN_REUSED","token_id":"mock-834f7fb24a"}}'
)


def _run_script(name, argv, env):
    return subprocess.run(
        [sys.executable, str(_SCRIPTS / name), *argv],
        capture_output=True, text=True, env=env, timeout=30,
    )


def test_tamper_signature_changes_one_character_in_the_middle():
    token = "headpart.payloadpart.AAABBBCCCDDDEEE"
    bad = lib.tamper_signature(token)
    old_parts = token.split(".")
    new_parts = bad.split(".")
    old_signature = old_parts[2]
    new_signature = new_parts[2]
    changed = [i for i, (a, b) in enumerate(zip(old_signature, new_signature)) if a != b]
    assert len(changed) == 1
    index = changed[0]
    assert index == len(old_signature) // 2
    assert 0 < index < len(old_signature) - 1


def test_tamper_signature_keeps_head_payload_length_and_shape():
    token = "headpart.payloadpart.AAABBBCCCDDDEEE"
    bad = lib.tamper_signature(token)
    assert len(bad) == len(token)
    assert len(bad.split(".")) == 3
    assert bad.split(".")[0] == token.split(".")[0]
    assert bad.split(".")[1] == token.split(".")[1]


def test_log_has_action_code_finds_the_real_rejected_line(tmp_path):
    path = tmp_path / "merged.jsonl"
    path.write_text(REAL_REUSED_LINE + "\n", encoding="utf-8")
    assert lib.log_has_action_code(path, "probe-reuse-b", "TOKEN_REUSED") is True


def test_log_has_action_code_rejects_a_different_code_or_key(tmp_path):
    path = tmp_path / "merged.jsonl"
    path.write_text(REAL_REUSED_LINE + "\n", encoding="utf-8")
    assert lib.log_has_action_code(path, "probe-reuse-b", "TOKEN_INVALID") is False
    assert lib.log_has_action_code(path, "probe-reuse-c", "TOKEN_REUSED") is False


def test_reused_plan_exits_zero_without_environment_and_names_both_keys():
    done = _run_script("twin_token_reused.py", ["--plan"], {})
    out = done.stdout + done.stderr
    assert done.returncode == 0
    assert "token-reused-first" in out
    assert "token-reused-second" in out


def test_tampered_plan_exits_zero_without_environment():
    done = _run_script("twin_token_tampered.py", ["--plan"], {})
    assert done.returncode == 0


def test_reused_script_without_brain_key_exits_two_and_names_it():
    done = _run_script("twin_token_reused.py", [], {})
    out = done.stdout + done.stderr
    assert done.returncode == 2
    assert "TWIN_KEY_CITY_BRAIN" in out


class _FakeRun:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_call_tool_passes_the_tool_name_and_json_args(monkeypatch):
    recorded = {}

    def fake_run(cmd, **kwargs):
        recorded["cmd"] = cmd
        return _FakeRun(returncode=0, stdout='is_error: False\n{"ok": true}\n')

    monkeypatch.setattr(lib.subprocess, "run", fake_run)
    reply = lib._call_tool("k", "actuate", {"a": 1})
    assert reply == {"ok": True}
    cmd = recorded["cmd"]
    assert cmd[cmd.index("--tool") + 1] == "actuate"
    assert cmd[cmd.index("--args") + 1] == '{"a": 1}'
    assert cmd[cmd.index("--key") + 1] == "k"


def test_call_tool_drops_the_key_from_a_failure(monkeypatch):
    def fake_run(cmd, **kwargs):
        return _FakeRun(returncode=1, stdout="", stderr="bad request for secret-key-value")

    monkeypatch.setattr(lib.subprocess, "run", fake_run)
    with pytest.raises(lib.TriggerError) as err:
        lib._call_tool("secret-key-value", "actuate", {})
    assert "secret-key-value" not in str(err.value)


def test_require_signed_twin_checks_token_mode(monkeypatch):
    def fake_unsigned(key, tool, args):
        return {"token_mode": "unsigned"}

    monkeypatch.setattr(lib, "_call_tool", fake_unsigned)
    with pytest.raises(lib.TriggerError) as err:
        lib.require_signed_twin("k")
    assert "signed Twin" in str(err.value)

    def fake_signed(key, tool, args):
        return {"token_mode": "signed"}

    monkeypatch.setattr(lib, "_call_tool", fake_signed)
    assert lib.require_signed_twin("k") is None
