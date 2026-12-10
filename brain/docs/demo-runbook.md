# Demo runbook: the three layers together

The real Twin → the Twin team's relay → the real Guardian → the guardian bridge → the City Brain, and back to the
Twin through the twin bridge. One command starts it all, Ctrl+C stops it all. Checked live on 9 December 2026.

## Once, before the first demo

| Layer | Setup | Check |
|---|---|---|
| Broker | `cd brain && python tools/setup.py && docker compose up -d broker` | port 8883 open |
| Brain | `cd brain && python -m venv .venv && .venv/bin/pip install -r requirements.txt` | `.venv/bin/python -m pytest -q` |
| Twin | `cd twin && python -m venv .venv && .venv/bin/pip install -e . -r requirements-brainlink.txt`, then `python -m twin.make_env` (writes `twin/.env`) | `twin/.env` has `TWIN_KEY_CITY_BRAIN` |
| Guardian | `cd guardian && make install` (makes `guardian/.venv`) | `make test` |
| LLM (optional) | Ollama with `qwen2.5-coder:7b` on `127.0.0.1:11434`, here or forwarded from another machine | `curl http://127.0.0.1:11434/api/tags` |

The keys shared by the relay, the Guardian and the guardian bridge are made by the start script the first time, in
`brain/secrets/demo-keys.env` (git-ignored, readable by you only). No file of the Twin or the Guardian is changed.

## Start

```bash
cd brain
python tools/demo_stack.py --dashboard                 # mock LLM (no GPU)
python tools/demo_stack.py --dashboard --llm remote    # Qwen on another machine (e.g. Colab over Tailscale + socat)
python tools/demo_stack.py --dashboard --llm ollama    # Qwen on this machine
```

It starts, in order and each only once the previous one answers:
1. the Twin (`:8000`, live clock)
2. the Guardian (`:8100`)
3. the relay (`:8101`)
4. the Brain with both bridges (`:8090` timeline, `:8095` graph)
5. the Twin dashboard (`:8080`)

Each program's output goes to `brain/logs/demo/<name>.log`. When it prints `[demo] ready`, open:

| Screen | URL |
|---|---|
| Brain timeline (incidents, decisions, commands, Guardian verdicts and alerts) | http://127.0.0.1:8090 |
| Twin dashboard (map, live values, scenarios) | http://127.0.0.1:8080 |
| Guardian timeline (its own audit events; paste `BRAIN_API_KEY` from `secrets/demo-keys.env`) | http://127.0.0.1:8100/timeline |

## What to show

Trigger each scenario from a second terminal in `brain/`: `python tools/real_twin_check.py --twin-env-file ../twin/.env --only <name>`. It starts the Twin's scenario and prints PASS / FAIL.

| Step | `--only` | What happens | Where to look |
|---|---|---|---|
| 1. Calm city | `calm` | Nothing: no incident, no command, every Guardian verdict `trusted` | Brain timeline stays quiet |
| 2. **Fake flood** (WAT-01 = 180 cm, the organisers' T5) | `fake` | Detection holds the flood for the Guardian; the Guardian says `untrusted`, isolates the sensor, raises `spoofing`; no incident, no valve | Brain timeline: red `guardian_alert` row and the quarantine; Twin dashboard: the fake value on WAT-01 |
| 3. Stuck sensor | `stuck` | No incident | |
| 4. Replayed reading | `replay` | The old readings are refused by the Brain (`E_STALE`), the rest keeps flowing | Brain timeline: refused rows |
| 5. Real traffic jam | `jam` | See "Known limits" | |

All of them in one go: leave out `--only`.

## Stop

Ctrl+C in the terminal of `demo_stack.py`. It stops, in reverse order: the dashboard, the Brain, the relay, the
Guardian, the Twin. Then check that nothing is left: `ss -ltn | grep -E ':(8000|8080|8090|8100|8101) '` prints
nothing.

## Known limits (9 December)

- **The real jam is judged as spoofing by the Guardian.** Its corroboration is a vote of every camera in the zone and the zones next to it (0 agree / 7 disagree for a local jam), and the Twin's jam builds faster than its rate limits. The Guardian isolates the cameras and the Brain, correctly, does nothing. Reported on #17 with a proposal (corroborate with the road neighbours: TRF-01 → TRF-07, TRF-04). Until it is fixed, show the jam with `--no-guardian` (the Brain's mock Guardian): the Brain opens the jam and sends `priority` to the signals.
- **Commands do not go through the Guardian:** Brain → twin bridge → Twin. The Guardian's own containment calls to the Twin fail (HTTP 404: the relay has no command side), so its isolation holds inside the Guardian only.
- **The Guardian only judges cameras, water level and flow** (what the relay sends). Power, air quality and calls reach the Brain without a verdict.
- **The Guardian listens on all network interfaces** (`0.0.0.0:8100`, set in its own config). Run the demo on a trusted network.

## If something goes wrong

| Message | Fix |
|---|---|
| `no broker on :8883` | `cd brain && docker compose up -d broker` |
| `port(s) already in use` | a Twin, Guardian or Brain from an earlier run is still up: stop it (`ss -ltnp` shows which) |
| `missing .../guardian/.venv/...` | `cd guardian && make install`, or `--guardian-python <python with the Guardian installed>` |
| `twin/.env has no TWIN_KEY_CITY_BRAIN` | `cd twin && python -m twin.make_env` |
| `<name> stopped at start` | read `brain/logs/demo/<name>.log` |
| Brain timeline: LLM offline | `--llm remote`: check `curl http://127.0.0.1:11434/api/tags` (Colab runtime and `socat` running) |
