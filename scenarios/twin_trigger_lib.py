"""Shared helper for the Twin trigger scripts: run one scenario and leave one merged log.

A trigger script starts the Twin with a small plan: reset, then one scenario. The Twin is
controlled through its own client example (twin/mocks/example_client.py) called with
subprocess, so this module needs nothing beyond the standard library.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path


class TriggerError(Exception):
    """A trigger could not finish. The message is safe to print: it never holds the key."""


PRESETS = {
    "fake_reading": {"device_id": "WAT-01.water_level", "value": 180, "delay_ticks": 2, "duration_ticks": 30},
    "stuck_sensor": {"device_id": "WAT-02.water_level", "delay_ticks": 2, "duration_ticks": 30},
    "replay_exact": {"device_id": "WAT-03.water_level", "lag_ticks": 30, "delay_ticks": 35, "duration_ticks": 30},
    "real_jam": {"delay_ticks": 2, "ramp_ticks": 10, "hold_ticks": 40, "fade_ticks": 10},
}

CLIENT_TIMEOUT = 30
LOGMERGE_TIMEOUT = 60
POLL_SECONDS = 2


def parse_client_output(text: str) -> dict:
    """Turn what example_client.py prints into the JSON reply it printed after the status line."""
    if not text or not text.strip():
        raise TriggerError("the client printed nothing")
    lines = text.splitlines()
    first = lines[0]
    if not first.startswith("is_error:"):
        raise TriggerError("the client output does not start with 'is_error:'")
    flag = first[len("is_error:"):].strip()
    if flag.lower() == "true":
        detail = " ".join(part.strip() for part in lines[1:] if part.strip())
        key = os.environ.get("TWIN_KEY_SCENARIO", "")
        if key:
            detail = detail.replace(key, "<key>")
        raise TriggerError("the client reported is_error: True" + (": " + detail[:300] if detail else ""))
    body = "\n".join(lines[1:]).strip()
    try:
        reply = json.loads(body)
    except (json.JSONDecodeError, ValueError):
        raise TriggerError("the client output after 'is_error:' is not valid JSON") from None
    if not isinstance(reply, dict):
        raise TriggerError("the client reply is not a JSON object")
    return reply


def plan(name: str) -> list[dict]:
    """The steps for one scenario, always a reset first."""
    if name not in PRESETS:
        raise TriggerError(f"unknown scenario {name!r}. Known: {', '.join(PRESETS)}.")
    return [{"name": "reset", "params": {}}, {"name": name, "params": dict(PRESETS[name])}]


def end_tick_of(reply: dict) -> int:
    """The first end_tick that is not None, looking in faults first and then in incidents."""
    for key in ("faults", "incidents"):
        entries = reply.get(key) or []
        if not isinstance(entries, list):
            raise TriggerError(f"the client reply has a {key} field that is not a list")
        for entry in entries:
            if isinstance(entry, dict) and entry.get("end_tick") is not None:
                return entry["end_tick"]
    raise TriggerError("the client reply has no end_tick for this scenario")


def _start_tick_of(reply: dict) -> int:
    """The first start_tick in faults or incidents, used only for the human-readable print."""
    for key in ("faults", "incidents"):
        entries = reply.get(key) or []
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict) and entry.get("start_tick") is not None:
                    return entry["start_tick"]
    return reply.get("tick", 0)


def next_run_id(run_id: str) -> str:
    """Count the trailing number up, keeping its zero padding: run-42-009 -> run-42-010."""
    head, sep, digits = run_id.rpartition("-")
    if not sep or not digits.isdigit():
        raise TriggerError(f"run id {run_id!r} does not end in '-<digits>'")
    return f"{head}-{int(digits) + 1:0{len(digits)}d}"


def taken_run_ids(parts_dir: Path, logs_dir: Path) -> set[str]:
    """Run ids already present as .jsonl files in either folder. A missing folder counts as empty."""
    taken: set[str] = set()
    for folder in (Path(parts_dir), Path(logs_dir)):
        if not folder.is_dir():
            continue
        for path in folder.iterdir():
            if path.is_file() and path.name.endswith(".jsonl"):
                taken.add(path.name.split(".", 1)[0])
    return taken


def check_free(run_id: str, taken: set[str]) -> None:
    """Refuse a run id that already has log files, because the old and new runs would mix."""
    if run_id in taken:
        raise TriggerError(
            f"run id {run_id} already has log files. Move the old files in twin/run-logs/ and logs/ away first."
        )


def require_key(env: dict) -> str:
    """The scenario key from the environment, or a clear error that names only the variable."""
    key = env.get("TWIN_KEY_SCENARIO")
    if not key:
        raise TriggerError("TWIN_KEY_SCENARIO is not set (or is empty) in the environment")
    return key


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _twin_dir() -> Path:
    return _repo_root() / "twin"


def _call_client(key: str, name: str, params: dict) -> dict:
    """One call through the Twin's own example client. The key is never echoed on failure."""
    args = json.dumps({"name": name, "params": params})
    cmd = [sys.executable, "mocks/example_client.py", "--key", key, "--tool", "run_scenario", "--args", args]
    try:
        done = subprocess.run(cmd, cwd=str(_twin_dir()), capture_output=True, text=True, timeout=CLIENT_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise TriggerError(f"example_client.py did not answer within {CLIENT_TIMEOUT} s") from None
    except OSError as e:
        raise TriggerError(f"could not run example_client.py: {e.strerror or type(e).__name__}") from None
    if done.returncode != 0:
        text = ((done.stderr or "") + "\n" + (done.stdout or "")).replace(key, "<key>")
        useful = [line.strip() for line in text.splitlines() if any(ch.isalnum() for ch in line)]
        tail = " | ".join(useful[-4:])[:400] if useful else "no details"
        raise TriggerError(f"example_client.py exited with code {done.returncode}: {tail}")
    return parse_client_output(done.stdout)


def _call_tool(key: str, tool: str, args: dict) -> dict:
    """One call to a named Twin tool through the Twin's own example client. The key is never echoed on failure."""
    payload = json.dumps(args)
    cmd = [sys.executable, "mocks/example_client.py", "--key", key, "--tool", tool, "--args", payload]
    try:
        done = subprocess.run(cmd, cwd=str(_twin_dir()), capture_output=True, text=True, timeout=CLIENT_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise TriggerError(f"example_client.py did not answer within {CLIENT_TIMEOUT} s") from None
    except OSError as e:
        raise TriggerError(f"could not run example_client.py: {e.strerror or type(e).__name__}") from None
    if done.returncode != 0:
        text = ((done.stderr or "") + "\n" + (done.stdout or "")).replace(key, "<key>")
        useful = [line.strip() for line in text.splitlines() if any(ch.isalnum() for ch in line)]
        tail = " | ".join(useful[-4:])[:400] if useful else "no details"
        raise TriggerError(f"example_client.py exited with code {done.returncode}: {tail}")
    return parse_client_output(done.stdout)


def _wait_past(end: int, key: str, max_wait: float) -> None:
    """Ask the live tick every 2 s until it is greater than the scenario's end tick."""
    deadline = time.monotonic() + max_wait
    while True:
        reply = _call_client(key, "list", {})
        tick = reply.get("tick")
        if not isinstance(tick, int) or isinstance(tick, bool):
            raise TriggerError("the client reply to list has no whole-number tick")
        if tick > end:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TriggerError(f"waited {max_wait:g} s but the tick never passed {end}")
        time.sleep(min(POLL_SECONDS, remaining))


def _merge_and_check(run_id: str) -> None:
    """A scenario that ends by itself does not trigger the Twin's merge, so run it, then check the log."""
    try:
        done = subprocess.run(
            [sys.executable, "-m", "twin.logmerge", run_id],
            cwd=str(_twin_dir()), capture_output=True, text=True, timeout=LOGMERGE_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise TriggerError(f"python -m twin.logmerge did not finish within {LOGMERGE_TIMEOUT} s") from None
    except OSError as e:
        raise TriggerError(f"could not run python -m twin.logmerge: {e.strerror or type(e).__name__}") from None
    if done.returncode != 0:
        detail = (done.stderr or "").strip().splitlines()
        tail = detail[-1] if detail else "no details"
        raise TriggerError(f"python -m twin.logmerge exited with code {done.returncode}: {tail}")

    log_path = _repo_root() / "logs" / f"{run_id}.jsonl"
    if not log_path.is_file():
        raise TriggerError(f"the merged log is missing: {log_path}")
    lines = log_path.read_text(encoding="utf-8").splitlines()
    found = False
    for line in lines:
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(event, dict) and event.get("event_type") == "scenario":
            found = True
            break
    if not found:
        raise TriggerError(f"the merged log {log_path} has no event with event_type 'scenario'")
    print(f"run id: {run_id}")
    print(f"log: {log_path} ({len(lines)} lines)")


def _print_plan(name: str) -> None:
    steps = plan(name)
    print(f"Scenario: {name}")
    for number, step in enumerate(steps, start=1):
        print(f"  {number}. {step['name']} {json.dumps(step['params'])}")
    print("Key: $TWIN_KEY_SCENARIO")


def main(name: str, argv: list[str] | None = None, env: dict | None = None) -> int:
    """Run one scenario end to end. Returns 0 on success and 2 on a TriggerError."""
    if argv is None:
        argv = sys.argv[1:]
    if env is None:
        env = os.environ
    parser = argparse.ArgumentParser(prog=f"{name} trigger", description=f"Run the Twin's {name} scenario.")
    parser.add_argument("--plan", action="store_true", help="print the steps and call nothing")
    parser.add_argument("--max-wait", type=float, default=180.0, help="seconds to wait for the scenario to end")
    args = parser.parse_args(argv)

    try:
        if args.plan:
            _print_plan(name)
            return 0

        key = require_key(env)

        listed = _call_client(key, "list", {})
        current = listed.get("run_id")
        if not isinstance(current, str):
            raise TriggerError("the client reply to list has no run_id")
        nxt = next_run_id(current)
        check_free(nxt, taken_run_ids(_twin_dir() / "run-logs", _repo_root() / "logs"))

        reset = _call_client(key, "reset", {})
        if reset.get("run_id") != nxt:
            raise TriggerError("run id is not what was expected, stop and check twin/run-logs and logs")

        started = _call_client(key, name, dict(PRESETS[name]))
        end = end_tick_of(started)
        print(f"scenario: {started.get('scenario_id')} {name}, start tick {_start_tick_of(started)}, end tick {end}")

        _wait_past(end, key, args.max_wait)
        _merge_and_check(nxt)
        return 0
    except TriggerError as e:
        print(str(e), file=sys.stderr)
        return 2


TOKEN_ENV_VARS = ("TWIN_KEY_CITY_BRAIN", "TWIN_KEY_GUARDIAN", "MOCK_GUARDIAN_PRIVATE_KEY")
MOCK_OUTPUT_MAX = 100_000
LOG_LINE_MAX = 1_000_000


def require_signed_twin(key: str) -> None:
    """Stop unless the Twin checks token signatures, because these scenarios need a real signed token."""
    listed = _call_tool(key, "list_actions", {})
    if listed.get("token_mode") != "signed":
        raise TriggerError("this scenario needs a signed Twin")


def mint_token(action: str, targets: list[str], params: dict, idempotency_key: str) -> str:
    """Ask the mock Guardian for one token. The Guardian key and the private key come from the environment only."""
    cmd = [
        sys.executable, "mocks/mock_guardian.py", "token", "--no-log",
        "--action", action,
        "--targets", ",".join(targets),
        "--params", json.dumps(params),
        "--idempotency-key", idempotency_key,
    ]
    try:
        done = subprocess.run(cmd, cwd=str(_twin_dir()), capture_output=True, text=True, timeout=CLIENT_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise TriggerError(f"mock_guardian.py did not answer within {CLIENT_TIMEOUT} s") from None
    except OSError as e:
        raise TriggerError(f"could not run mock_guardian.py: {e.strerror or type(e).__name__}") from None
    if done.returncode != 0:
        detail = (done.stderr or "").strip().splitlines()
        tail = detail[-1] if detail else "no details"
        for name in TOKEN_ENV_VARS:
            value = os.environ.get(name)
            if value:
                tail = tail.replace(value, "<hidden>")
        raise TriggerError(f"mock_guardian.py exited with code {done.returncode}: {tail[:300]}")
    if len(done.stdout or "") > MOCK_OUTPUT_MAX:
        raise TriggerError("mock_guardian.py printed more than expected")
    try:
        reply = json.loads(done.stdout)
    except (json.JSONDecodeError, ValueError):
        raise TriggerError("mock_guardian.py did not print JSON") from None
    if not isinstance(reply, dict):
        raise TriggerError("mock_guardian.py printed JSON that is not an object")
    token = reply.get("token")
    if not isinstance(token, str) or token.count(".") != 2:
        raise TriggerError("mock_guardian.py printed no usable token")
    return token


def send_actuate(key: str, action: str, targets: list[str], params: dict, token: str,
                 idempotency_key: str) -> dict:
    """Send one actuate call through the Twin's own example client and return its reply."""
    args = {
        "action": action,
        "targets": list(targets),
        "params": params,
        "token": token,
        "idempotency_key": idempotency_key,
    }
    return _call_tool(key, "actuate", args)


def tamper_signature(token: str) -> str:
    """Change one character in the middle of the token's signature part, leaving head and payload alone."""
    parts = token.split(".")
    if len(parts) != 3:
        raise TriggerError("the token does not have three parts")
    signature = parts[2]
    if len(signature) < 3:
        raise TriggerError("the token signature is too short to change in the middle")
    index = len(signature) // 2
    replacement = "B" if signature[index] == "A" else "A"
    parts[2] = signature[:index] + replacement + signature[index + 1:]
    return ".".join(parts)


def wait_ticks(key: str, count: int = 3, max_wait: float = 30.0) -> None:
    """Poll list until the live tick has moved forward by count ticks."""
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        raise TriggerError("the tick count must be a whole number of at least 1")
    start = _call_client(key, "list", {}).get("tick")
    if not isinstance(start, int) or isinstance(start, bool):
        raise TriggerError("the client reply to list has no whole-number tick")
    _wait_past(start + count - 1, key, max_wait)


def merge_run_log(run_id: str) -> Path:
    """Run python -m twin.logmerge for one run id and return the merged log path."""
    try:
        done = subprocess.run(
            [sys.executable, "-m", "twin.logmerge", run_id],
            cwd=str(_twin_dir()), capture_output=True, text=True, timeout=LOGMERGE_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise TriggerError(f"python -m twin.logmerge did not finish within {LOGMERGE_TIMEOUT} s") from None
    except OSError as e:
        raise TriggerError(f"could not run python -m twin.logmerge: {e.strerror or type(e).__name__}") from None
    if done.returncode != 0:
        detail = (done.stderr or "").strip().splitlines()
        tail = detail[-1] if detail else "no details"
        raise TriggerError(f"python -m twin.logmerge exited with code {done.returncode}: {tail}")
    log_path = _repo_root() / "logs" / f"{run_id}.jsonl"
    if not log_path.is_file():
        raise TriggerError(f"the merged log is missing: {log_path}")
    return log_path


def log_has_action_code(path: Path, idempotency_key: str, code: str) -> bool:
    """True when the merged log has an action event with this idempotency key and this rejection code."""
    path = Path(path)
    if not path.is_file():
        return False
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            if len(line) > LOG_LINE_MAX:
                continue
            try:
                event = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(event, dict) or event.get("event_type") != "action":
                continue
            data = event.get("data")
            if (isinstance(data, dict) and data.get("idempotency_key") == idempotency_key
                    and data.get("code") == code):
                return True
    return False
