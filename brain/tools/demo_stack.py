"""Start the whole triplet for a demo, in order, and stop it with Ctrl+C.

    python tools/demo_stack.py                       # Twin, Guardian, relay, Brain (mock LLM)
    python tools/demo_stack.py --llm ollama          # the real LLM on this machine (127.0.0.1:11434)
    python tools/demo_stack.py --llm remote          # the real LLM on another machine (Colab over Tailscale)
    python tools/demo_stack.py --dashboard           # also the Twin's dashboard (:8080)
    python tools/demo_stack.py --no-guardian         # Twin + Brain only, the Brain's mock Guardian

Run from brain/. Order: broker check, Twin (:8000, TWIN_CLOCK_START=now), Guardian (:8100), the Twin team's
relay (:8101), the Brain with both bridges (:8090 timeline, :8095 graph), optionally the Twin dashboard (:8080).
Each program's output goes to logs/demo/<name>.log. Ctrl+C stops them in reverse order.

Keys. The Twin's own keys come from twin/.env (python -m twin.make_env). The keys shared by the Twin's relay, the
Guardian and the Brain's guardian bridge (TWIN_KEY_RELAY, TWIN_HMAC_KEY, TWIN_API_KEY, GUARDIAN_HMAC_KEY,
BRAIN_API_KEY, OPS_API_KEY, and TWIN_TOOLS_API_KEY for the relay's command door) are read from secrets/demo-keys.env, made once with random values when missing
(git-ignored, 0600). They are passed as environment variables: no file of the Twin or the Guardian is changed.

The Guardian runs with its own Python (guardian/.venv, made by `cd guardian && make install`), or --guardian-python.
"""

from __future__ import annotations

import argparse
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BRAIN = Path(__file__).resolve().parents[1]
ROOT = BRAIN.parent
SHARED_KEYS = ["TWIN_KEY_RELAY", "TWIN_HMAC_KEY", "TWIN_API_KEY", "GUARDIAN_HMAC_KEY", "BRAIN_API_KEY", "OPS_API_KEY",
               "TWIN_TOOLS_API_KEY"]   # the last: the relay's command door (#30), the Guardian's containment orders


def venv_python(folder: Path) -> Path:
    return folder / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")


def read_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def shown(path: Path) -> str:
    """A path as short as possible for messages: relative to brain/ when it is inside."""
    try:
        return str(path.resolve().relative_to(BRAIN))
    except ValueError:
        return str(path)


def demo_keys(path: Path) -> dict[str, str]:
    keys = read_env(path)
    missing = [k for k in SHARED_KEYS if not keys.get(k)]
    if missing:
        keys.update({k: secrets.token_hex(24) for k in missing})
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(f"{k}={keys[k]}\n" for k in SHARED_KEYS), encoding="utf-8")
        os.chmod(path, 0o600)
        print(f"[demo] made {len(missing)} shared key(s) in {shown(path)}")
    return keys


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def wait_for(name: str, check, timeout_s: float, proc: subprocess.Popen | None) -> None:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if proc is not None and proc.poll() is not None:
            raise SystemExit(f"[demo] {name} stopped at start (exit {proc.returncode}): see logs/demo/{name}.log")
        if check():
            return
        time.sleep(0.5)
    raise SystemExit(f"[demo] {name} not ready after {timeout_s:g} s: see logs/demo/{name}.log")


def guardian_ready() -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8100/health", timeout=2) as r:
            return r.status == 200
    except OSError:
        return False


class Stack:
    def __init__(self, log_dir: Path):
        self.log_dir = log_dir
        self.procs: list[tuple[str, subprocess.Popen]] = []

    def start(self, name: str, cmd: list[str], cwd: Path, env: dict[str, str]) -> subprocess.Popen:
        log = open(self.log_dir / f"{name}.log", "a", encoding="utf-8")
        log.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(cmd)}\n")
        log.flush()
        kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        p = subprocess.Popen(cmd, cwd=cwd, env={**os.environ, **env}, stdout=log, stderr=subprocess.STDOUT, **kw)
        self.procs.append((name, p))
        print(f"[demo] {name} started (pid {p.pid}), log: logs/demo/{name}.log")
        return p

    def stop(self) -> None:
        for name, p in reversed(self.procs):
            if p.poll() is None:
                try:
                    p.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
                except OSError:
                    pass
        deadline = time.monotonic() + 15
        for name, p in reversed(self.procs):
            try:
                p.wait(max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                p.kill()
            print(f"[demo] {name} stopped")


def main() -> int:
    sys.stdout.reconfigure(line_buffering=True)          # progress shows at once, also when piped to a file
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--llm", choices=["mock", "ollama", "remote"], default="mock",
                    help="mock (no GPU), ollama (this machine), remote (Ollama forwarded to 127.0.0.1:11434)")
    ap.add_argument("--no-guardian", action="store_true", help="no real Guardian: the Brain's mock Guardian")
    ap.add_argument("--dashboard", action="store_true", help="also start the Twin's dashboard (:8080)")
    ap.add_argument("--guardian-python", type=Path, default=venv_python(ROOT / "guardian"),
                    help="a Python with the Guardian installed (default guardian/.venv, `make install` in guardian/)")
    ap.add_argument("--keys", type=Path, default=BRAIN / "secrets/demo-keys.env")
    args = ap.parse_args()

    twin_py, brain_py = venv_python(ROOT / "twin"), venv_python(BRAIN)
    for p, how in ((twin_py, "cd twin && python -m venv .venv && pip install -e ."), (brain_py, "see brain/README.md")):
        if not p.is_file():
            raise SystemExit(f"[demo] missing {p}: {how}")
    if not args.no_guardian and not args.guardian_python.is_file():
        raise SystemExit(f"[demo] missing {args.guardian_python}: cd guardian && make install (or --guardian-python)")
    twin_env = read_env(ROOT / "twin/.env")
    if not twin_env.get("TWIN_KEY_CITY_BRAIN") and not os.environ.get("TWIN_KEY_CITY_BRAIN"):
        raise SystemExit("[demo] twin/.env has no TWIN_KEY_CITY_BRAIN: cd twin && python -m twin.make_env")
    if not port_open(8883):
        raise SystemExit("[demo] no broker on :8883: cd brain && docker compose up -d broker")
    busy = [p for p in (8000, 8090, 8095, 8100, 8101) + ((8080,) if args.dashboard else ()) if port_open(p)]
    if busy:
        raise SystemExit(f"[demo] port(s) already in use: {busy} (a Twin, Guardian or Brain still running?)")

    keys = {} if args.no_guardian else demo_keys(args.keys)
    log_dir = BRAIN / "logs/demo"
    log_dir.mkdir(parents=True, exist_ok=True)
    stack = Stack(log_dir)
    stop = {"now": False}
    signal.signal(signal.SIGINT, lambda *_: stop.update(now=True))
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: stop.update(now=True))
    try:
        p = stack.start("twin", [str(twin_py), "-m", "twin"], ROOT / "twin",
                        {**twin_env, **keys, "TWIN_CLOCK_START": "now"})
        wait_for("twin", lambda: port_open(8000), 60, p)

        if not args.no_guardian:
            (log_dir / "guardian").mkdir(exist_ok=True)
            p = stack.start("guardian", [str(args.guardian_python), "-m", "guardian.main"], ROOT / "guardian",
                            {**keys, "LOG_DIR": str(log_dir / "guardian"), "TWIN_BASE_URL": "http://127.0.0.1:8101",
                             "GUARDIAN_DB_PATH": str(log_dir / "guardian/guardian.db")})
            wait_for("guardian", guardian_ready, 60, p)
            p = stack.start("relay", [str(twin_py), "-m", "twin.relay"], ROOT / "twin", {**twin_env, **keys})
            wait_for("relay", lambda: port_open(8101), 60, p)

        brain_cmd = [str(brain_py), "run.py", "--real-twin"]
        brain_cmd += ["--mocks", "guardian"] if args.no_guardian else ["--real-guardian"]
        if args.llm == "mock":
            brain_cmd.append("--mock-llm")
        brain_env = {k: v for k, v in twin_env.items() if k.startswith("TWIN_KEY_")}
        if not args.no_guardian:
            brain_env |= {"GUARDIAN_BRAIN_API_KEY": keys["BRAIN_API_KEY"], "GUARDIAN_VERDICT_KEY": keys["GUARDIAN_HMAC_KEY"]}
        if args.llm == "remote":
            have = [v for v in os.environ.get("BRAIN_CONFIG_OVERLAY", "").split(",") if v.strip()]
            brain_env["BRAIN_CONFIG_OVERLAY"] = ",".join(have + ["config/overlays/remote-llm"])
        p = stack.start("brain", brain_cmd, BRAIN, brain_env)
        wait_for("brain", lambda: port_open(8090), 90, p)

        if args.dashboard:
            p = stack.start("dashboard", [str(twin_py), "-m", "twin.dashboard"], ROOT / "twin", {})
            wait_for("dashboard", lambda: port_open(8080), 60, p)

        print("\n[demo] ready")
        print("  Brain timeline   http://127.0.0.1:8090")
        if not args.no_guardian:
            print(f"  Guardian         http://127.0.0.1:8100/timeline  (API key: BRAIN_API_KEY in {shown(args.keys)})")
        if args.dashboard:
            print("  Twin dashboard   http://127.0.0.1:8080")
        print("  Scenarios        python tools/real_twin_check.py --twin-env-file ../twin/.env --only fake,jam")
        print("  Ctrl+C stops everything\n")
        while not stop["now"]:
            for name, proc in stack.procs:
                if proc.poll() is not None:
                    print(f"[demo] {name} stopped by itself (exit {proc.returncode}): see logs/demo/{name}.log")
                    stop["now"] = True
            time.sleep(1)
    finally:
        print("\n[demo] stopping")
        stack.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
