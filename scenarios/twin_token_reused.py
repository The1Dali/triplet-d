"""Send one signed action, then send the same token again with a new idempotency key, and leave one merged log.

The script checks that the Twin is in signed mode, guards the next run id, resets the Twin, mints a
token with the mock Guardian, sends the action once (expected: committed), sends the same token a
second time with a different key (expected: TOKEN_REUSED), then merges the Twin's part file and
checks the merged log.

The Twin must already be running from the twin/ folder. Get the keys into the environment (the
values are never printed):

    export TWIN_KEY_CITY_BRAIN=$(grep '^TWIN_KEY_CITY_BRAIN=' twin/.env | cut -d= -f2-)
    export TWIN_KEY_GUARDIAN=$(grep '^TWIN_KEY_GUARDIAN=' twin/.env | cut -d= -f2-)
    export TWIN_KEY_SCENARIO=$(grep '^TWIN_KEY_SCENARIO=' twin/.env | cut -d= -f2-)
    export MOCK_GUARDIAN_PRIVATE_KEY=$(grep '^private' <file written by token_tool.py keygen> | awk '{print $NF}')

Old log files with the same run id make the script refuse before it resets anything: move the
old files in twin/run-logs/ and logs/ away first.
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import twin_trigger_lib  # noqa: E402

ACTION = "set_signal_plan"
TARGETS = ["TRF-01"]
PARAMS = {"plan": "normal"}
FIRST_KEY = "token-reused-first"
SECOND_KEY = "token-reused-second"
ENV_NAMES = ("TWIN_KEY_CITY_BRAIN", "TWIN_KEY_GUARDIAN", "MOCK_GUARDIAN_PRIVATE_KEY", "TWIN_KEY_SCENARIO")


def _print_plan() -> None:
    print("Scenario: token used twice")
    print("  1. check the Twin is in signed mode")
    print("  2. refuse a run id that already has log files")
    print("  3. reset the Twin")
    print(f"  4. mint a token for {ACTION} on {','.join(TARGETS)} with key {FIRST_KEY}")
    print(f"  5. actuate with {FIRST_KEY}, expect committed, then actuate the same token with {SECOND_KEY}, "
          "expect TOKEN_REUSED")
    print(f"  6. wait a few ticks, merge the log and check for {SECOND_KEY} with TOKEN_REUSED")
    print("Keys: $TWIN_KEY_CITY_BRAIN, $TWIN_KEY_GUARDIAN, $TWIN_KEY_SCENARIO, $MOCK_GUARDIAN_PRIVATE_KEY")


def _reply_fields(reply: dict) -> str:
    return json.dumps({"status": reply.get("status"), "code": reply.get("code"), "message": reply.get("message")})


def main(argv: list[str] | None = None, env: dict | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if env is None:
        env = os.environ
    parser = argparse.ArgumentParser(prog="token reused trigger", description="Run the Twin's token reuse scenario.")
    parser.add_argument("--plan", action="store_true", help="print the steps and call nothing")
    parser.add_argument("--max-wait", type=float, default=60.0, help="seconds to wait for a few ticks")
    args = parser.parse_args(argv)

    try:
        if args.plan:
            _print_plan()
            return 0

        for name in ENV_NAMES:
            if not env.get(name):
                raise twin_trigger_lib.TriggerError(f"{name} is not set (or is empty) in the environment")

        brain_key = env["TWIN_KEY_CITY_BRAIN"]
        scenario_key = env["TWIN_KEY_SCENARIO"]

        twin_trigger_lib.require_signed_twin(brain_key)
        print("1. signed Twin: yes")

        listed = twin_trigger_lib._call_client(scenario_key, "list", {})
        current = listed.get("run_id")
        if not isinstance(current, str):
            raise twin_trigger_lib.TriggerError("the client reply to list has no run_id")
        nxt = twin_trigger_lib.next_run_id(current)
        twin_trigger_lib.check_free(
            nxt,
            twin_trigger_lib.taken_run_ids(twin_trigger_lib._twin_dir() / "run-logs",
                                           twin_trigger_lib._repo_root() / "logs"),
        )
        print(f"2. next run id {nxt} has no log files")

        reset = twin_trigger_lib._call_client(scenario_key, "reset", {})
        if reset.get("run_id") != nxt:
            raise twin_trigger_lib.TriggerError("run id is not what was expected, stop and check twin/run-logs and logs")
        print(f"3. reset: {nxt}")

        token = twin_trigger_lib.mint_token(ACTION, TARGETS, PARAMS, FIRST_KEY)
        print(f"4. token minted for {ACTION} on {','.join(TARGETS)}")

        first = twin_trigger_lib.send_actuate(brain_key, ACTION, TARGETS, PARAMS, token, FIRST_KEY)
        if first.get("status") != "committed" or first.get("code") is not None:
            print(f"the first send was not committed: {_reply_fields(first)}", file=sys.stderr)
            return 1
        second = twin_trigger_lib.send_actuate(brain_key, ACTION, TARGETS, PARAMS, token, SECOND_KEY)
        if second.get("code") != "TOKEN_REUSED" or second.get("action_id") is not None:
            print(f"the second send was not refused with TOKEN_REUSED: {_reply_fields(second)}", file=sys.stderr)
            return 1
        print("5. first send committed, second send refused with TOKEN_REUSED")

        twin_trigger_lib.wait_ticks(scenario_key, 3, args.max_wait)
        log_path = twin_trigger_lib.merge_run_log(nxt)
        if not twin_trigger_lib.log_has_action_code(log_path, SECOND_KEY, "TOKEN_REUSED"):
            print(f"the merged log {log_path} has no {SECOND_KEY} action with TOKEN_REUSED", file=sys.stderr)
            return 1
        print(f"6. merged log: {log_path}; {SECOND_KEY} with TOKEN_REUSED found")
        print("result: pass")
        return 0
    except twin_trigger_lib.TriggerError as e:
        print(str(e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
