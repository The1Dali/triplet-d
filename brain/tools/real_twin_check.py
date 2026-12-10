"""Live checks of the Brain against the REAL Twin (from brain/). Exit code 0 = every check passed.

    python tools/real_twin_check.py                              # every check except the Twin restart
    python tools/real_twin_check.py --only calm,jam
    python tools/real_twin_check.py --twin-stop-cmd "pkill -f 'python -m twin$'" \\
        --twin-start-cmd "cd ../twin && TWIN_CLOCK_START=now .venv/bin/python -m twin"   # adds the restart check
    python tools/real_twin_check.py --json logs/real-twin-check.json

Needs, already running: the real Twin, the broker, and the Brain with whatever feeds it the Twin's readings
(our bridge: `python run.py --real-twin --mocks guardian --mock-llm`, or another publisher such as the Twin
team's Brain link). The Twin's scenario key: env TWIN_KEY_SCENARIO, or --twin-env-file ../twin/.env.

Each check starts one of the Twin's own scenarios (run_scenario) and then reads the Brain's module logs
(logs/input.jsonl, detection.jsonl, output.jsonl, scoring.jsonl) for that time window. It changes nothing in
the Brain. The jam check expects commands, acks and effects only when the Brain's city description declares
actuators (a readings-only publisher has none); otherwise it checks detection only.

Checks (about 7 min in all):
  calm     60 s of normal city: no incident, no command, no rejected message
  fake     WAT-01 reports 180 cm (above the flood alert): no flood, no valve command
  stuck    TRF-03 speed frozen: no incident, no rejected message
  replay   an old PWR-03 reading re-sent: no incident, the Brain refuses that reading (and only it), the
           other readings keep flowing
  jam      real_jam at TRF-01: traffic_jam in industrial; with actuators also priority sent, acked, effect seen
           on the signal's own speed sensor
  restart  (only with --twin-stop-cmd / --twin-start-cmd) the Brain sees the Twin offline, then online, gets the
           city again and accepts readings
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BRAIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRAIN))

from src.common import config  # noqa: E402
from src.twin_bridge.__main__ import TwinSession  # noqa: E402

CHECKS = ("calm", "fake", "stuck", "replay", "jam", "restart")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Logs:
    """The Brain's module logs (paths from each module's config `logging.file`)."""

    def __init__(self) -> None:
        self.files = {m: config.resolve(config.load(m).get("logging", {}).get("file") or f"logs/{m}.jsonl")
                      for m in ("input", "detection", "output", "scoring")}

    def events(self, module: str, since: str, event: str | None = None, until: str | None = None) -> list[dict]:
        out = []
        path = self.files[module]
        if not path.exists():
            return out
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                ts = d.get("ts", "")
                if ts < since or (until and ts > until) or (event and d.get("event") != event):
                    continue
                out.append(d)
        return out

    def incidents(self, since: str) -> list[tuple[str, str]]:
        return [(e.get("type"), e.get("zone_id")) for e in self.events("detection", since, "incident_opened")]

    def commands(self, since: str) -> list[tuple[str, str]]:
        return [(e.get("target_id"), e.get("action")) for e in self.events("output", since, "command_sent")]

    def rejected(self, since: str) -> list[dict]:
        return self.events("input", since, "message_rejected")

    def accepted_rate(self, since: str) -> list[float]:
        return [float(e.get("msgs_per_s", 0)) for e in self.events("input", since, "input_stats")]

    def actuators_declared(self) -> int | None:
        """Actuators in the newest city description the Brain loaded (None if none seen)."""
        loaded = self.events("input", "", "city_description_loaded")
        if not loaded:
            return None
        m = re.search(r"(\d+) actuators", loaded[-1].get("summary") or "")
        return int(m.group(1)) if m else None


class Runner:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.logs = Logs()
        self.results: list[dict[str, Any]] = []

    def check(self, name: str, ok: bool, detail: Any) -> None:
        self.results.append({"check": name, "ok": bool(ok), "detail": detail})
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}", flush=True)

    async def scenario(self, name: str, params: dict[str, Any]) -> dict[str, Any]:
        async with TwinSession(self.args.twin_url, self.args.key, 10) as twin:
            return await twin.call("run_scenario", {"name": name, "params": params})

    async def calm(self) -> None:
        t0 = now_iso(); print(f"\n[calm] 60 s of normal city ({t0})", flush=True)
        await asyncio.sleep(60)
        self.check("calm: no incident", not self.logs.incidents(t0), self.logs.incidents(t0) or "none")
        self.check("calm: no command", not self.logs.commands(t0), self.logs.commands(t0) or "none")
        self.check("calm: no rejected message", not self.logs.rejected(t0), f"{len(self.logs.rejected(t0))} rejected")

    async def fake(self) -> None:
        t0 = now_iso(); print(f"\n[fake] WAT-01 reports 180 cm for 45 ticks ({t0})", flush=True)
        await self.scenario("fake_reading", {"device_id": "WAT-01.water_level", "value": 180, "delay_ticks": 1,
                                             "duration_ticks": 45})
        await asyncio.sleep(55)
        floods = [i for i in self.logs.incidents(t0) if i[0] == "flood"]
        valves = [c for c in self.logs.commands(t0) if "valve" in (c[0] or "")]
        self.check("fake water: no flood incident", not floods, floods or "none")
        self.check("fake water: no valve command", not valves, valves or "none")
        await asyncio.sleep(10)

    async def stuck(self) -> None:
        t0 = now_iso(); print(f"\n[stuck] TRF-03 speed frozen for 60 ticks ({t0})", flush=True)
        await self.scenario("stuck_sensor", {"device_id": "TRF-03.avg_speed", "delay_ticks": 1, "duration_ticks": 60})
        await asyncio.sleep(65)
        self.check("stuck speed: no incident", not self.logs.incidents(t0), self.logs.incidents(t0) or "none")
        self.check("stuck speed: no rejected message", not self.logs.rejected(t0), f"{len(self.logs.rejected(t0))} rejected")

    async def replay(self) -> None:
        before = self.logs.accepted_rate("")[-1:]           # the newest rate before the replay
        t0 = now_iso(); print(f"\n[replay] an old PWR-03 load reading re-sent, 30 ticks old, for 30 ticks ({t0})", flush=True)
        await self.scenario("replay_exact", {"device_id": "PWR-03.load_kw", "lag_ticks": 30, "delay_ticks": 1,
                                             "duration_ticks": 30})
        await asyncio.sleep(40)
        self.check("replay: no incident", not self.logs.incidents(t0), self.logs.incidents(t0) or "none")
        # agreed with the Twin team (PR #8): a replayed reading is sent unchanged (old id, old time), so the
        # Brain's input refuses it; nothing else may be refused
        rej = self.logs.rejected(t0)
        mine = [r for r in rej if "pwr-03-load-kw" in (r.get("topic") or "")]
        others = [r for r in rej if r not in mine]
        self.check("replay: the replayed reading is refused by the Brain (E_STALE / E_REPLAY)",
                   bool(mine) and all(r.get("code") in ("E_STALE", "E_REPLAY") for r in mine),
                   f"{len(mine)} refused, codes {sorted({r.get('code') for r in mine}) or '-'}")
        self.check("replay: no other message refused", not others,
                   f"{len(others)} others" + (f", e.g. {others[0].get('code')} {others[0].get('topic')}" if others else ""))
        rates = self.logs.accepted_rate(t0)
        ref = before[0] if before else None
        low = min(rates) if rates else None
        ok = ref is not None and low is not None and low >= 0.8 * ref
        self.check("replay: the Brain still gets the other readings", ok,
                   f"msgs/s before {ref}, lowest during {low}" if ref is not None else "no input_stats to compare")

    async def jam(self) -> None:
        ramp = int(self.args.jam_ramp_ticks)
        t0 = now_iso(); print(f"\n[jam] real_jam at TRF-01, ramp {ramp} ticks, hold 90 ticks ({t0})", flush=True)
        await self.scenario("real_jam", {"node_id": "TRF-01", "delay_ticks": 1, "ramp_ticks": ramp, "hold_ticks": 90,
                                         "fade_ticks": 10})
        await asyncio.sleep(65 + ramp)                   # the jam is fully built after the ramp
        inc = self.logs.incidents(t0)
        self.check("jam: traffic_jam opened in industrial", ("traffic_jam", "industrial") in inc, inc or "none")
        if not self.logs.actuators_declared():
            print("      (the city description declares no actuators: commands, acks and effects not checked)", flush=True)
        else:
            cmds = self.logs.commands(t0)
            signals = [c for c in cmds if c[1] == "priority" and "signal" in (c[0] or "")]
            self.check("jam: signal priority sent", bool(signals), cmds or "none")
            acks = [(e.get("target_id"), e.get("state")) for e in self.logs.events("output", t0, "command_acknowledged")]
            self.check("jam: commands acknowledged by the Twin", bool(acks) and len(acks) >= len(signals), acks or "none")
            sent = {e.get("command_id"): e.get("target_id") for e in self.logs.events("output", t0, "command_sent")}
            eff = [(sent.get(e.get("command_id"), ""), e.get("sensor_id", "")) for e in
                   self.logs.events("output", t0, "effect_confirmed")]
            own = all(t.removesuffix("-signal") == s.removesuffix("-avg-speed") for t, s in eff)
            self.check("jam: effect confirmed on the signal's own sensor", bool(eff) and own, eff or "none")
        print("      (waiting for the jam to end)", flush=True)
        await asyncio.sleep(45)

    async def restart(self) -> None:
        if not (self.args.twin_stop_cmd and self.args.twin_start_cmd):
            print("\n[restart] skipped: give --twin-stop-cmd and --twin-start-cmd", flush=True)
            return
        t0 = now_iso(); print(f"\n[restart] Twin stopped for 15 s, then started ({t0})", flush=True)
        subprocess.run(self.args.twin_stop_cmd, shell=True, cwd=BRAIN)
        await asyncio.sleep(15)
        t_mid = now_iso()
        off = [e for e in self.logs.events("input", t0, "layer_status") if e.get("layer") == "twin" and e.get("status") == "offline"]
        self.check("twin down: the Brain sees the Twin offline", bool(off), f"{len(off)} offline")
        subprocess.Popen(self.args.twin_start_cmd, shell=True, cwd=BRAIN, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        await asyncio.sleep(30)
        on = [e for e in self.logs.events("input", t_mid, "layer_status") if e.get("layer") == "twin" and e.get("status") == "online"]
        self.check("twin back: the Brain sees the Twin online", bool(on), f"{len(on)} online")
        loaded = self.logs.events("input", t_mid, "city_description_loaded")
        self.check("twin back: the Brain gets the city again", bool(loaded), f"{len(loaded)} city descriptions")
        t_after = now_iso()
        await asyncio.sleep(35)
        stats = self.logs.events("input", t_after, "input_stats")
        rej = self.logs.rejected(t_mid)
        self.check("twin back: readings accepted, none rejected", bool(stats) and stats[-1].get("accepted", 0) > 0 and not rej,
                   f"accepted {stats[-1].get('accepted') if stats else 0}, rejected {len(rej)}")

    async def run(self) -> int:
        for name in self.args.only:
            await getattr(self, name)()
        passed = sum(r["ok"] for r in self.results)
        print(f"\n{passed}/{len(self.results)} checks passed", flush=True)
        if self.args.json:
            Path(self.args.json).write_text(json.dumps({"finished": now_iso(), "results": self.results}, indent=1))
        return 0 if self.results and passed == len(self.results) else 1


def scenario_key(env_file: str | None) -> str:
    key = os.environ.get("TWIN_KEY_SCENARIO")
    if not key and env_file and Path(env_file).is_file():
        for line in Path(env_file).read_text(encoding="utf-8").splitlines():
            if line.startswith("TWIN_KEY_SCENARIO="):
                key = line.split("=", 1)[1].strip()
    if not key:
        sys.exit("missing the Twin's scenario key: set TWIN_KEY_SCENARIO or give --twin-env-file (ask the Twin team)")
    return key


def main() -> int:
    ap = argparse.ArgumentParser(description="Live checks of the Brain against the real Twin")
    ap.add_argument("--only", default=",".join(CHECKS), help=f"comma-separated, in order: {','.join(CHECKS)}")
    ap.add_argument("--twin-url", default=os.environ.get("TWIN_URL") or config.load("twin-bridge")["twin"]["url"])
    ap.add_argument("--twin-env-file", help="read TWIN_KEY_SCENARIO from this file (e.g. ../twin/.env)")
    ap.add_argument("--twin-stop-cmd", help="shell command that stops the Twin (restart check)")
    ap.add_argument("--twin-start-cmd", help="shell command that starts the Twin again (restart check)")
    ap.add_argument("--jam-ramp-ticks", type=int, default=10,
                    help="ticks the real jam takes to build up (Twin scenario ramp_ticks; the Guardian checks rates)")
    ap.add_argument("--json", help="also write the results here")
    args = ap.parse_args()
    args.only = [c for c in args.only.split(",") if c]
    unknown = set(args.only) - set(CHECKS)
    if unknown:
        ap.error(f"unknown check(s): {', '.join(sorted(unknown))}")
    args.key = scenario_key(args.twin_env_file)
    return asyncio.run(Runner(args).run())


if __name__ == "__main__":
    sys.exit(main())
