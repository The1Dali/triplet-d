"""Shared helper for the mock-layer trigger scripts: run the mock Brain and mock Guardian against the Twin.

A mock-layer script resets the live Twin, starts one of the mock Brain's scripted incidents (which asks the
mock Guardian for a token), waits for a few ticks, merges all three part files into one log, and checks that
the merged log holds events from the Twin, the Guardian and the Brain.

The Twin must already be running from the twin/ folder. Get the scenario key into the environment (the value
is never printed):

    export TWIN_KEY_SCENARIO=$(grep '^TWIN_KEY_SCENARIO=' twin/.env | cut -d= -f2-)

The mock Brain reads its own keys (TWIN_KEY_CITY_BRAIN, TWIN_KEY_GUARDIAN and, for a signed Twin,
MOCK_GUARDIAN_PRIVATE_KEY) from the environment or twin/.env. This helper passes none of them and prints
nothing about them.

Old log files with the same run id make the script refuse before it resets anything: move the old files in
twin/run-logs/ and logs/ away first.
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import twin_trigger_lib  # noqa: E402


PRESETS = {
    "real_jam_approved": {
        "flag": "--real-jam",
        "mode": "approve",
        "timeout": None,
        "expect_outcome": "committed",
        "expect_reason": None,
        "wanted_layers": {"twin", "guardian", "brain"},
    },
    "fake_reading_refused": {
        "flag": "--fake-jam",
        "mode": "refuse",
        "timeout": None,
        "expect_outcome": "not_sent",
        "expect_reason": "GUARDIAN_REFUSED",
        "wanted_layers": {"twin", "guardian", "brain"},
    },
    "guardian_silent": {
        "flag": "--fake-jam",
        "mode": "silent",
        "timeout": 5,
        "expect_outcome": "not_sent",
        "expect_reason": "GUARDIAN_TIMEOUT",
        "wanted_layers": {"twin", "brain"},
    },
}

MOCK_TIMEOUT = 150
WAIT_TICKS = 3
MAX_WAIT_SECONDS = 180.0
STDERR_LINE_MAX = 300
WANTED_LAYERS = {"twin", "guardian", "brain"}
SECRET_ENV_VARS = (
    "TWIN_KEY_SCENARIO",
    "TWIN_KEY_CITY_BRAIN",
    "TWIN_KEY_GUARDIAN",
    "MOCK_GUARDIAN_PRIVATE_KEY",
)


def _preset(preset):
    """The settings for a preset name, or the preset dict itself when a caller already has one."""
    if isinstance(preset, str):
        try:
            return PRESETS[preset]
        except KeyError:
            raise twin_trigger_lib.TriggerError(
                f"unknown mock preset {preset!r}. Known: {', '.join(PRESETS)}."
            ) from None
    if isinstance(preset, dict):
        return preset
    raise twin_trigger_lib.TriggerError("a preset must be a preset name or a preset dict")


def wanted_layers(preset) -> set[str]:
    """The layers the merged log of this preset should hold."""
    return set(_preset(preset)["wanted_layers"])


def build_command(preset) -> list[str]:
    """The mock Brain command for one preset. No --no-log or --log-dir: the parts go to the Twin's own folder."""
    settings = _preset(preset)
    command = [
        sys.executable,
        "mocks/mock_brain.py",
        "incident",
        settings["flag"],
        "--guardian-mode",
        settings["mode"],
    ]
    if settings["timeout"] is not None:
        command.extend(["--guardian-timeout", str(settings["timeout"])])
    return command


def check_outcome(preset, result) -> str | None:
    """None when the mock printed the expected outcome (and reason); otherwise a short, safe complaint.

    The complaint names only the expected and found outcome and reason. It never includes evidence or tokens.
    """
    settings = _preset(preset)
    expected_outcome = settings["expect_outcome"]
    expected_reason = settings["expect_reason"]
    if not isinstance(result, dict):
        return f"expected outcome {expected_outcome!r}, but the mock printed {type(result).__name__}, not a JSON object"
    found_outcome = result.get("outcome")
    found_reason = result.get("reason")
    if found_outcome == expected_outcome and (expected_reason is None or found_reason == expected_reason):
        return None
    return (
        f"expected outcome {expected_outcome!r} with reason {expected_reason!r}, "
        f"found outcome {found_outcome!r} with reason {found_reason!r}"
    )


def layers_in_log(path) -> set[str]:
    """The set of 'layer' values in a merged log. Lines that are not JSON objects are skipped."""
    layers: set[str] = set()
    with Path(path).open("r", encoding="utf-8") as handle:
        for line in handle:
            try:
                event = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(event, dict):
                continue
            layer = event.get("layer")
            if isinstance(layer, str):
                layers.add(layer)
    return layers


def merge_run_log_with_parts(run_id: str) -> tuple[Path, list[str]]:
    """Merge the Twin's part file with the Brain's and Guardian's parts for one run id.

    Only <run id>.brain.jsonl and <run id>.guardian.jsonl are passed; any other file in the folder, including
    private part files, is never included. Returns the merged log path and the part file names that were passed.
    """
    parts_dir = twin_trigger_lib._twin_dir() / "run-logs"
    names: list[str] = []
    paths: list[str] = []
    for layer in ("brain", "guardian"):
        name = f"{run_id}.{layer}.jsonl"
        path = parts_dir / name
        if path.is_file():
            names.append(name)
            paths.append(str(path))
    command = [sys.executable, "-m", "twin.logmerge", run_id]
    if names:
        command.extend(["--parts", *paths])
    try:
        done = subprocess.run(
            command,
            cwd=str(twin_trigger_lib._twin_dir()),
            capture_output=True,
            text=True,
            timeout=twin_trigger_lib.LOGMERGE_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise twin_trigger_lib.TriggerError(
            f"python -m twin.logmerge did not finish within {twin_trigger_lib.LOGMERGE_TIMEOUT} s"
        ) from None
    except OSError as e:
        raise twin_trigger_lib.TriggerError(
            f"could not run python -m twin.logmerge: {e.strerror or type(e).__name__}"
        ) from None
    if done.returncode != 0:
        detail = (done.stderr or "").strip().splitlines()
        tail = detail[-1] if detail else "no details"
        raise twin_trigger_lib.TriggerError(f"python -m twin.logmerge exited with code {done.returncode}: {tail}")
    log_path = twin_trigger_lib._repo_root() / "logs" / f"{run_id}.jsonl"
    if not log_path.is_file():
        raise twin_trigger_lib.TriggerError(f"the merged log is missing: {log_path}")
    return log_path, names


def _last_stderr_line(text: str, env: dict) -> str:
    """The last stderr line, short enough to print, with any known key values hidden."""
    lines = (text or "").strip().splitlines()
    line = lines[-1][:STDERR_LINE_MAX] if lines else "no stderr"
    for source in (env, os.environ):
        for name in SECRET_ENV_VARS:
            value = source.get(name)
            if value:
                line = line.replace(value, "<hidden>")
    return line


def _print_plan(name: str) -> None:
    settings = _preset(name)
    printable = ["python", *build_command(name)[1:]]
    reason = settings["expect_reason"]
    wanted = settings["expect_outcome"] + (f" with reason {reason}" if reason else "")
    print(f"Scenario: {name}")
    print("  1. list the current run id and refuse if the next one already has log files")
    print("  2. reset the Twin")
    print(f"  3. run {' '.join(printable)}")
    print(f"  4. check the mock printed outcome {wanted}")
    print(f"  5. wait {WAIT_TICKS} ticks")
    print(
        "  6. merge the Twin, Brain and Guardian part files with "
        "python -m twin.logmerge <run id> --parts <each part file found>"
    )
    print(f"  7. check the merged log has the {', '.join(sorted(wanted_layers(name)))} layers")


def main(name: str, argv: list[str] | None = None, env: dict | None = None) -> int:
    """Run one mock-layer scenario end to end. Returns 0 on success, 1 on a wrong result, and 2 on TriggerError."""
    if argv is None:
        argv = sys.argv[1:]
    if env is None:
        env = os.environ
    parser = argparse.ArgumentParser(
        prog=f"{name} mock trigger", description=f"Run the mock layers for the Twin's {name} scenario."
    )
    parser.add_argument("--plan", action="store_true", help="print the steps and call nothing")
    args = parser.parse_args(argv)

    try:
        if args.plan:
            _print_plan(name)
            return 0

        key = twin_trigger_lib.require_key(env)

        listed = twin_trigger_lib._call_client(key, "list", {})
        current = listed.get("run_id")
        if not isinstance(current, str):
            raise twin_trigger_lib.TriggerError("the client reply to list has no run_id")
        run_id = twin_trigger_lib.next_run_id(current)
        twin_trigger_lib.check_free(
            run_id,
            twin_trigger_lib.taken_run_ids(
                twin_trigger_lib._twin_dir() / "run-logs",
                twin_trigger_lib._repo_root() / "logs",
            ),
        )

        reset = twin_trigger_lib._call_client(key, "reset", {})
        if reset.get("run_id") != run_id:
            raise twin_trigger_lib.TriggerError(
                "run id is not what was expected, stop and check twin/run-logs and logs"
            )

        try:
            done = subprocess.run(
                build_command(name),
                cwd=str(twin_trigger_lib._twin_dir()),
                capture_output=True,
                text=True,
                timeout=MOCK_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            raise twin_trigger_lib.TriggerError(
                f"mocks/mock_brain.py did not finish within {MOCK_TIMEOUT} s"
            ) from None
        except OSError as e:
            raise twin_trigger_lib.TriggerError(
                f"could not run mocks/mock_brain.py: {e.strerror or type(e).__name__}"
            ) from None

        try:
            result = json.loads(done.stdout or "")
        except (json.JSONDecodeError, ValueError):
            result = None
        if done.returncode != 0 or not isinstance(result, dict):
            print(_last_stderr_line(done.stderr, env), file=sys.stderr)
            return 1

        problem = check_outcome(name, result)
        if problem is not None:
            print(problem, file=sys.stderr)
            return 1

        listed = twin_trigger_lib._call_client(key, "list", {})
        tick = listed.get("tick")
        if not isinstance(tick, int) or isinstance(tick, bool):
            raise twin_trigger_lib.TriggerError("the client reply to list has no whole-number tick")
        twin_trigger_lib._wait_past(tick + WAIT_TICKS - 1, key, MAX_WAIT_SECONDS)

        log_path, part_files = merge_run_log_with_parts(run_id)

        missing = wanted_layers(name) - layers_in_log(log_path)
        if missing:
            found = ", ".join(part_files) if part_files else "none"
            print(
                f"the merged log is missing layers: {', '.join(sorted(missing))}; "
                f"part files found: {found}",
                file=sys.stderr,
            )
            return 1

        print("result: pass")
        print(f"copy logs/{run_id}.jsonl to a scenario-named file before you stop the Twin")
        return 0
    except twin_trigger_lib.TriggerError as e:
        print(str(e), file=sys.stderr)
        return 2
