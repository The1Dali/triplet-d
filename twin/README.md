# Twin layer (Trinity, Triplet D)

The Twin is the simulated city: sensors that report readings, actuators that act on the city, and a set of tools
the City Brain and the Guardian call. It runs on its own. This README only covers the Twin. How the three layers
fit together will be in the root `INTEGRATION.md` (still a draft). What the Twin sends and receives is in `INTERFACE.md`.

**Status (3 Dec 2026): 727 tests pass and 18 are skipped (fresh `pytest` run inside `twin/`).** This is the Phase 1 Twin carried into Triplet D. It has not been run against Triplet D's Brain or Guardian yet. Built: the city generated from a seed, a simulated clock, 120 sensor readings per tick on the live feed and through `get_readings`, one key per caller (plus an optional fourth, the `relay`, which exists only when `TWIN_KEY_RELAY` is set and may only read, preview and actuate), `actuate` behind the token gate with idempotency and caps, dry-run preview (`preview_action`), containment tools, attack scenarios and one real incident (`real_jam`), the run log, the dashboard, scripted stand-ins for the Brain and the Guardian (`mocks/`), and optional TimescaleDB history and Redis action state (both off by default). Not built: two-step commit, undo of committed actions, and actuator effects on the city. The signed-token check (Ed25519) is built and tested but off in the default config (see "Known limits right now").

## Run it

You need Python 3.12.

```
cd twin
python -m venv .venv
# Windows:  .venv\Scripts\activate        Linux/macOS:  source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
pip install -e . --no-deps
python -m twin.make_env        # writes .env with three new random keys (nothing is printed, open the file to see them)
python -m twin
```

Then open http://127.0.0.1:8000/health. Never commit `.env`. The repo is public, so the fake keys in `.env.example`
(`dev-...-change-me`) are known to everyone. Use them only for a quick test on your own machine (`cp .env.example .env`
on Linux/macOS, `copy .env.example .env` on Windows). The Twin then prints a warning at start. For any run that
another machine can reach (the compose stack, a joint run, a demo) use `python -m twin.make_env`. To get new keys later,
run `python -m twin.make_env --force` (it replaces only the three key lines).

Try a call as another layer would make it. In each terminal, first load the keys of `.env` into it (Linux/macOS/Git Bash):

```
set -a; . ./.env; set +a
python mocks/example_client.py --key $TWIN_KEY_CITY_BRAIN
python mocks/example_client.py --key $TWIN_KEY_CITY_BRAIN --tool list_nodes --args '{"domain": "water"}'
```

## Command the Twin by hand (practice for the demo)

Use two terminals, both inside `twin/` with the venv active. Commands use bash quoting (Linux, macOS, Git Bash).
`$TWIN_KEY_CITY_BRAIN` is the Brain's key from `.env`, `$TWIN_KEY_GUARDIAN` is the Guardian's and `$TWIN_KEY_SCENARIO` is the scenario key. In every terminal, load them once with `set -a; . ./.env; set +a`.

**Terminal 1: start the Twin and leave it running**

```
python -m twin
```

You should see "38 nodes" and a warning that tokens are unsigned (that is expected for now). Stop it with Ctrl+C.

**Terminal 2: look around**

```
set -a; . ./.env; set +a
K=$TWIN_KEY_CITY_BRAIN
python mocks/example_client.py --key $K                                   # get_capabilities: who am I, which tools
python mocks/example_client.py --key $K --tool get_clock                  # run id, tick, simulated time
python mocks/example_client.py --key $K --tool list_nodes --args '{"domain": "water"}'
python mocks/example_client.py --key $K --tool get_readings --args '{"node_id": "WAT-01"}'
python mocks/example_client.py --key $K --tool list_actions               # actions, risk, caps, which nodes can carry them
curl http://127.0.0.1:8000/health                                         # no key needed
curl -N -H "Authorization: Bearer $K" http://127.0.0.1:8000/events        # the live feed, one event per second (Ctrl+C to stop)
```

Add `?max_events=3` to the feed address to make it stop by itself. Without a key the feed answers HTTP 401.

**Make the Twin act (`actuate`)**

The Twin refuses every action that has no token from Guardian. You can make test tokens yourself, as below, or let the mock Guardian do it (see "Stand-ins").
Ask the clock for the `run_id`, then:

```
T=$(python mocks/token_tool.py make --run-id run-42-001 --action set_valve_position --targets WAT-01 --params '{"position": 40}' --ttl 3600)
python mocks/example_client.py --key $K --tool actuate --args "{\"action\":\"set_valve_position\",\"targets\":[\"WAT-01\"],\"params\":{\"position\":40},\"token\":\"$T\",\"idempotency_key\":\"try-1\"}"
```

* **Always pass `--ttl 3600`.** The tool's default is 30 simulated seconds counted from the Twin's start time, so once the Twin has been
  running for half a minute a default token comes back `TOKEN_EXPIRED`. (The expiry uses the simulated clock, not your wall clock.)
* A token works once. Make a new token and use a new `idempotency_key` for each new action. Sending the same key again with the same
  request gives back the first answer with `"replayed": true` (this is what a retry looks like).
* Good things to show: no token (`TOKEN_MISSING`), same token twice (`TOKEN_REUSED`), a token for 10 % used on 40 % (`TOKEN_MISMATCH`),
  three valves in one request (`CAP_EXCEEDED`, the cap for water is 2), a valve at 150 (`INVALID_PARAMS`, this one fails as an error, not a rejection).
* Try the same call with Guardian's key: `FORBIDDEN: 'guardian' may not call actuate`. Only the Brain (and the optional relay) asks for actions, Guardian only approves them.

**The hidden scenario tool** (works since 7 Oct)

```
python mocks/example_client.py --key $TWIN_KEY_SCENARIO --tool run_scenario --args '{"name": "list"}'
python mocks/example_client.py --key $TWIN_KEY_SCENARIO --tool run_scenario --args '{"name": "fake_reading"}'
python mocks/example_client.py --key $TWIN_KEY_SCENARIO --tool run_scenario --args '{"name": "stuck_sensor", "params": {"device_id": "AIR-01.pm25", "duration_ticks": 60}}'
```

One command starts an attack. With no `params` each one has a default sensor, so `fake_reading` is the stock fake-reading case: `WAT-01.water_level` reports 180 cm while the real level stays about 40.

| Name | What the sensor does |
|---|---|
| `fake_reading` | Reports a made-up `value`. The true value does not change. |
| `stuck_sensor` | Keeps repeating the last value it reported before the fault. |
| `replay_exact` | Re-sends an old reading exactly as it was (same `reading_id`, old tick and time), `lag_ticks` old. |
| `real_jam` | Not an attack: a REAL traffic jam (see below). |
| `list`, `stop`, `reset` | List the scenarios. Stop one (`{"scenario_id": "sc-0001"}`). Start a new run (new run id, clock at 0, everything forgotten). With `clock.start: now` the new run starts at the real time of the reset. |

Params for the attacks: `device_id`, `channel` (only for sensors with channels), `delay_ticks` (at least 1, default 2: a fault never changes readings that were already sent), `duration_ticks` (default: until stopped), plus `value` or `lag_ticks`. Two faults on the same sensor at the same time are refused. A replay needs `lag_ticks` of history first, so at the very start of a run it answers `START_TOO_EARLY`.

It only shows up for the scenario key (try `get_capabilities` with each key and compare).

**The real jam (`real_jam`, added 2 Nov).** The attacks above only change what a sensor REPORTS. `real_jam` changes the real value, like a real jam would: every sensor at the node then reports what is really there.

```
python mocks/example_client.py --key $TWIN_KEY_SCENARIO --tool run_scenario --args '{"name": "real_jam"}'
python mocks/example_client.py --key $TWIN_KEY_SCENARIO --tool run_scenario --args '{"name": "real_jam", "params": {"node_id": "TRF-01", "hold_ticks": 20}}'
```

With no `params` it starts at SH-05 (the first traffic node that carries a signal) 2 ticks later. What it does:

* **Shape.** It builds up over `ramp_ticks` (default 10), holds the peak for `hold_ticks` (default 40), fades over `fade_ticks` (default 10) and ends by itself. It never jumps, because a sudden jump looks like a fake reading to a rate-of-change check. `stop` ends it at once, with no fade.
* **At the centre node:** `congestion_index` goes to 90, `vehicle_count` to 120 and `avg_speed` to 8. That passes the Phase 1 Brain's jam rule (index of at least 80 on two ticks in a row), which the mock Brain copies.
* **Neighbours.** Traffic nodes linked to the centre feel `spread` (default 0.35) of the jam: about 50 on the index, so they clearly rise but do not trip the rule. A fake spike is a lone sensor; a real jam also moves its neighbours. Air-quality neighbours and every other sensor stay as they were. `spread: 0` keeps the jam on one node.
* **Same seed, same run.** The values depend only on the seed, the tick and the jam record, so a replay gives the same run. Nothing before the start tick changes.
* **Logged.** The readings it moves are written to the run log as `reading` events linked to the jam's `started` event, so a verdict can point at them. The true values go only to the private file.
* **Params:** `node_id` (a traffic node), `delay_ticks`, `ramp_ticks`, `hold_ticks`, `fade_ticks`, `spread`. Two jams that share a node at the same time are refused (`INCIDENT_ALREADY_ACTIVE`); a jam on a far node is fine.
* **Real incident plus an attack at the same time:** start `real_jam`, then a `fake_reading` on any sensor (for example a fake low value on a neighbour that hides its rise).
* **Does not react to actions yet.** A signal change does not ease the jam. The Brain's action is logged and committed, but the city does not answer.

## What you can see today

| You want to | Works now? | How |
|---|---|---|
| See that the Twin is alive, which seed, which tick | Yes | `/health` |
| Watch live readings | Yes, as text | `/events` with curl (120 readings per tick) |
| List nodes, readings, actions, the clock | Yes | `example_client.py` tools above |
| Make the Twin act through the trust gate | Yes, with test tokens | `token_tool.py` plus `actuate` |
| See the city as a map and a timeline screen (R3) | **Yes** | `python -m twin.dashboard`, see "The dashboard" below. The map and timeline show logged events; the newest sensor values come from the Twin's live feed, so a quiet Twin still shows a moving tick |
| Start a scenario with one command or button (R2) | **Yes, one command** | `run_scenario` starts an attack or the real jam. One trigger script per scenario is not in this repo yet (see "Scenario scripts"). There is no button yet |
| A log file for every run (R2) | **Yes, the Twin's part** | see "The run log" below. The format (JSON Lines, one part file per layer) is the Twin's own, used in Phase 1. Triplet D has not agreed one yet. The merged file only holds the other layers' events once they write their parts |
| Mock Brain and mock Guardian that call the Twin on their own (R1) | **Yes**, thin scripted stand-ins made by the Twin team | `python mocks/mock_brain.py incident --fake-jam`, see "Stand-ins" below |
| Faults, attacks and one real incident | **Yes**, fake reading, stuck sensor, exact replay, and the real traffic jam `real_jam` | `run_scenario` above |
| An actuator changing a sensor | **No**, not built | `actuate` stores the commanded value and nothing reacts (a signal change does not ease the jam) |

The generator (see below) also writes `topology.json` with every node's position.

## The run log

Every run leaves a log (R2). Two steps, so three layers never write into one file at the same time:

1. While the Twin runs, it writes its **own part file**: `run-logs/<run_id>.twin.jsonl` (one JSON object per line, git-ignored). A second file, `run-logs/<run_id>.twin-private.jsonl`, holds the **true values** behind faked readings. It is never merged and never shared.
2. A **merge** puts all the parts in time order into one file for the repo: `../logs/<run_id>.jsonl`. The Twin does this by itself when a scenario is stopped, on `reset`, and on Ctrl+C. You can also run it by hand, and add the partners' part files:

```
python -m twin.logmerge run-42-001
python -m twin.logmerge run-42-001 --parts ../brain/run-logs/run-42-001.brain.jsonl ../guardian/run-logs/run-42-001.guardian.jsonl
```

Running it again is safe, the file is rebuilt from the parts every time. Since 27 Oct the Twin's own merge also picks up `run-logs/<run_id>.guardian.jsonl` and `run-logs/<run_id>.brain.jsonl` when they sit in its folder (only those two names, never the private file; a file of another run is skipped with a warning), so a stand-in's or a partner's events are not wiped when the Twin merges. A new run (a new `run_id`) starts with `run_scenario` `reset`, and gets its own file.

**Known gap: partner part files in their own folders.** The Phase 1 decision (9 Oct, old triplet) was that every layer writes `run-logs/<run_id>.<layer>.jsonl` in its OWN folder (`brain/run-logs`, `guardian/run-logs`). The Twin's automatic merge (scenario stop, `reset`, Ctrl+C) only looks in `twin/run-logs/`, so it does not see those files. The Twin's own events always reach `../logs/<run_id>.jsonl`; a partner's events reach it only if you do one of these before or after the run:

1. copy the partner's part file into `twin/run-logs/` (keep the exact name, and the same `run_id` as the Twin's current run), then stop the scenario or run `reset` again; or
2. run the merge by hand with the partner files, as in the second command above.

A partner file whose `run_id` differs from the Twin's current one (for example after a `reset`, which gives a new run id) is skipped with a warning. The dashboard does not depend on the merge: it reads the part files from its `dashboard.sources` folders directly. This is a documented limit, not a fix (decided 2 Nov, no time before the freeze).

What the Twin writes: `scenario` (run started, scenario started or stopped), `reading` (only readings that a scenario fault touched, 120 per tick would be huge), `action` (what `actuate` answered, with the token's ID, never the token) and `containment` (isolate, quarantine, rollback, release). Every line has `run_id`, `event_id`, `timestamp` (simulated time), `tick`, `wall` (real clock, orders events inside one tick), `layer`, `event_type`, `caused_by`, `data`.

Limits: normal readings are not logged, so a verdict that points at one will not find it in the log. A restart reuses the run id, so the part file continues (numbering carries on, the tick goes back to 0). The log is for reading afterwards, layers must not read it to decide anything.

## Scenario scripts (R2)

The spec (R2) asks for one trigger and one log file per scenario. The Phase 1 triplet had one script per scenario and a saved log per run. Those scripts and logs stay in the old repository, because they name Phase 1 partners. Triplet D's scripts will go in `../scenarios/` (repo root, not inside `twin/`) and their logs in `../logs/`, once the partners' layers run. Until then, `run_scenario` starts each attack or the real jam with one command (see "Command the Twin by hand"), and the stand-ins in `mocks/` play the Brain and the Guardian.

## The dashboard (R3)

A live screen with a **city map** and a **timeline** of reading → verdict → decision → action. The map and the timeline come from the run logs. It also reads the Twin's live feed (`/events`) for the newest sensor values. It never calls a tool and never changes anything in the Twin.

```
python -m twin.dashboard --sample     # look at a made-up run first (needs no Twin and no partners)
python -m twin.dashboard              # the real thing: reads the folders in config/twin.yaml (dashboard.sources)
```

Then open http://127.0.0.1:8080. It needs no internet (no CDN, no fonts loaded from outside; Inter is bundled), so it works with the Wi-Fi off.

The page is black, white and grey; colour only appears on domains, trust and attacks. The one font is Inter (SIL Open Font License, files and licence in `src/twin/dashboard/fonts/`), served by the dashboard itself, so it also works offline.

The map and the timeline come from log files. Once a second (`dashboard.refresh_seconds`) the dashboard re-reads the log folders listed in `dashboard.sources` (in `config/twin.yaml`) and draws what is new. So start it from the `twin/` folder (the folders are relative to where you start it), and a layer shows up as soon as it writes a log part there. Logs of a partner on another computer only show if you copy them into one of those folders. The dashboard keeps the state of each run up to date event by event instead of rebuilding it, so it stays fast on long runs. A log file bigger than `dashboard.max_initial_read_mb` (default 100 MB, about 140,000 events) is read only from its end when the dashboard starts, and the page says so; set it to 0 to always read whole files. The `Whole run` timeline window still draws every event, so it gets slow on very long runs.

**Live values (added 27 Oct).** The dashboard also connects to the Twin's live feed (`GET /events`, SSE: one open connection the Twin keeps pushing readings on) and keeps the newest value of every sensor, nothing else. It shows a chip in the top bar (`LIVE · tick N`, or `feed lost` / `feed quiet` / `feed off` with the reason) and a "Live values" card: with nothing selected it counts the readings per tick, with a node clicked it lists that node's sensors with units. The feed needs a key and accepts only the City Brain's and the Guardian's, so the dashboard uses the City Brain's key from `TWIN_KEY_CITY_BRAIN` (environment or `twin/.env`) or `--feed-key`. If the Twin is down or refuses the key, the chip says so and the dashboard retries by itself; the map and timeline keep working. Turn it off with `--no-feed` or `dashboard.live_feed: false` (the Twin's address is `dashboard.feed_url`, default the `server` setting). The values are not drawn on the map.

What you see:
- **City map.** A black and white wireframe map section drawn in code around the node positions: one connected street network (every node sits on a street), outskirt streets that run off the edge, and a map frame with tick marks that cuts them off. Roads, nodes and the frame glow. It has no colour of its own and no district names. Colour only appears where it means something (the same positions always give the same map; the Twin's zones and `layout.json` are not changed). Every node is a hexagon from the node style spec, in its domain colour. **The shape is the trust state:** closed hexagon with a dot = Trusted, top and bottom sides missing = Degraded, an X = Untrusted, a padlock with corner brackets = Isolated (also used for quarantined, which adds a Q badge). Dimmer nodes have no Guardian verdict yet. A shared node (two domains) shows two colours. A pulsing red ring with ! means an attack is running there. Node names only show where something is going on, or on the node you click. **Layers** buttons switch a domain off (its nodes fade to grey, an isolated node keeps its lock). \"Connections\" draws the links between nodes (the selected node's links are always drawn). Click a node for its sensors and latest events. A legend under the map uses the same node pictures; it is drawn at its natural width (set in pixels) and only shrinks when the column is narrower.
- **Top bar (reworked 1 Nov).** Left: the run, written `Run 42-001 · seed 42` (the seed only when the log says it). Then the run picker, ONE status chip (the live feed's text, or `Log only · no live feed`), the SAMPLE DATA / STAND-IN LAYERS badges if they apply, ONE clock (simulated time and tick, from the live feed while it is up, otherwise from the newest log event, and it says which) and three small chips with the counts (a bold number, then the name: Untrusted, Cut off, Needs a person). The run picker stands alone, without a caption.
- **Timeline.** A row of steps (Reading, Verdict, Decision, Action) shows how many events each step has and which layer is still missing. Four lanes (Twin readings, Guardian verdicts, Brain decisions, Twin actions) with simulated time. Arrows show what caused what. Click an event and its whole chain lights up. Events of one lane on one tick that have no arrow are grouped into one numbered circle. Rework 1 Nov: the lane titles sit in their own column and nothing in the plot can be drawn over them (everything is clipped); **text under the events is off by default** (switch `Labels`; the selected event's chain always gets its text, and hovering any event shows its full text, including its real time); a label that would overlap another is left out, never drawn on top; the Twin's own events (started, run started, run ended) are called **system** events and hidden unless the `System events` switch is on. In the shared log they keep type `scenario`, so the partners' format did not change.
- **Run strip (2 Nov).** The thin strip above the lanes holds scenario flags, partner failures and the Twin's own system markers. System markers sit exactly on their tick; markers closer than 50 px become ONE dashed line with ONE text (for example `run started x5, twin started x5`, the hover text has the tick). Every text of the strip goes into one of two rows, a text that would touch another one is left out (its hover text stays), and near the right edge the text grows to the left.
- **Sessions (1 Nov).** A restarted Twin keeps the run id (`run-42-001`) but counts ticks from 0 again, so old and new events used to mix and the timeline showed events at tick 0. The dashboard now cuts a run id into sessions (a new one starts at a `run_started` / `twin_started` event, or when the tick falls back by more than 10) and shows only the newest. If there are older ones, a line says so and the switch `Show earlier sessions` brings them back (their ticks overlap). Events without a `wall` field join the newest session that began before their tick. Before a demo, run `run_scenario` with `reset` anyway: it gives a clean new run id.
- **Real time (1 Nov).** The table has a `Real time` column (HH:MM:SS.mmm, this computer's time zone) next to `Sim time`, and the event card and the hover text show it too. It comes from the optional `wall` field. Several events share one tick (the simulated clock is one tick per second), so the real time is what shows their true order. If every layer runs on one computer the clocks agree; on different computers they can differ by a few seconds. Events from a partner that does not write `wall` show no real time.
- **Side panels.** Running scenarios, "Needs a person" (escalations from the Brain), partner failures.
- **Table.** Every event, newest first. Click a row for its details.

How the arrows work: the Twin cannot know who asked it to do something, so the others say it in their own events. Verdict: `caused_by` holds the `reading_id` it judged. Guardian's approval event carries the same `token_id` as the Twin's `action` event, and the Brain's decision carries the same `idempotency_key`. The containment tools take an optional `caused_by` (for example Guardian's verdict id). If a link is missing, that event simply has no arrow. Nothing is guessed.

Limits: the trust cut-offs (0.8 and 0.5) are placeholders until Guardian publishes its own. The Guardian and Brain lanes stay empty until they write log parts in the same format (`--sample` shows how it looks when they do; the Twin team's stand-ins write them, every event marked `stand_in`, and the page then shows a STAND-IN LAYERS badge). The dashboard never reads `*-private.jsonl`. It shows what the layers LOGGED. The Twin does not log normal readings (109 per tick), so with no scenario running the map shows no verdicts or attacks, only the city (the LIVE chip and the Live values card show that the Twin is running). It was tested without a real browser (NiceGUI's simulated user, plus pictures of the drawings), so open it once in a browser and look for anything odd.

## Stand-ins: a mock Brain and a mock Guardian (R1)

Challenge rule R1 says each layer must run alone, with simple stand-ins for the other two. These are ours. They are small scripts that call the Twin the way the real Brain and the real Guardian would. They are **not** the Brain team's or the Guardian team's code, and they do not copy their logic. They follow a fixed script and judge nothing.

| File | What it plays |
|---|---|
| `mocks/mock_guardian.py` | Guardian. Hands out a permission token for one exact action, and calls the containment tools (`isolate_sensor`, `quarantine_device`, `release_device`). It behaves the way you tell it to (`--mode`, see below) |
| `mocks/mock_brain.py` | City Brain. Watches a traffic sensor, and when it sees a jam it asks the mock Guardian for a token and sends `actuate` |
| `mocks/mock_common.py` | Shared helper: where the Twin is, which key to use, a small MCP client |

Start the Twin in one terminal (`python -m twin`), then in a second terminal:

```
python mocks/mock_brain.py incident                      # waits up to 60 s for a jam. A calm Twin answers "no_incident"
python mocks/mock_brain.py incident --fake-jam           # starts a fake jam first, then the whole path runs
python mocks/mock_brain.py incident --real-jam           # starts a REAL jam first (true value moves), then the whole path runs
python mocks/mock_brain.py act --action set_valve_position --targets WAT-03 --params '{"position": 25}'
python mocks/mock_brain.py act --action set_signal_plan --targets TRF-01 --params '{"plan": "normal"}' --sends 2
python mocks/mock_guardian.py token --action set_signal_plan --targets TRF-01 --params '{"plan": "normal"}' --idempotency-key try-1
python mocks/mock_guardian.py isolate --devices WAT-01.water_level --reason "stuck sensor"
python mocks/mock_guardian.py release --devices WAT-01.water_level
```

The keys come from the environment (`TWIN_KEY_CITY_BRAIN`, `TWIN_KEY_GUARDIAN`, `TWIN_KEY_SCENARIO`) or from `twin/.env`, the same file the Twin reads. The Twin's address comes from `--url`, then `TWIN_URL`, then `server` in `config/twin.yaml`. Nothing is hard-coded.

**How the mock Guardian behaves** (`--guardian-mode` on the Brain, `--mode` on the Guardian):

| Mode | What it does | What the mock Brain then does |
|---|---|---|
| `approve` (default) | Gives a token | Sends the action. The Twin commits it |
| `refuse` | Says no | Sends nothing. Result `not_sent`, reason `GUARDIAN_REFUSED` |
| `slow` | Gives a token after `--slow-seconds` (default 2) | Waits. If that is longer than `--guardian-timeout` (default 3 real seconds), it gives up like `silent` |
| `silent` | Never answers | Gives up after `--guardian-timeout`. Result `not_sent`, reason `GUARDIAN_TIMEOUT` |

The token format follows the Twin's setting. An unsigned Twin gets our own unsigned token. A Twin with `tokens.mode: signed` gets Guardian's real `g1` token, signed with Ed25519 (a signature type with two keys: one signs, the other only checks). For that, make a key pair with `python mocks/token_tool.py keygen`, put the public key in a copy of `config/twin.yaml`, and give the mock Guardian the private key with `--private-key` or `MOCK_GUARDIAN_PRIVATE_KEY`. Never commit a private key.

The jam in `incident` follows the Phase 1 Brain team's jam rule, with their numbers copied: a congestion index of 80 % or more on two ticks in a row. A tick is one step of the simulated clock.

What they cannot do (say it in the demo):

* `--fake-jam` is a sensor lying, and the mock Brain acts on the lie. `--real-jam` is a real jam (scenario `real_jam`), and the mock Brain acts on it. Either way the mock Brain cannot tell them apart. The real Guardian is the one meant to distrust the lie and approve the real one. The mock Guardian does not read the feed and does not judge anything.
* They write run logs (`run-logs/<run_id>.guardian.jsonl` and `.brain.jsonl`, every event marked `stand_in: true`: verdict, decision, partner_failure, escalation), so a run shows reading, verdict, decision, action on the dashboard. `--no-log` turns that off and `--log-dir` changes the folder. Start the Twin, the dashboard and the stand-ins from the `twin/` folder so they share `run-logs/`.
* They are not a test of the real Brain or the real Guardian. A joint run with the real ones is a separate step.

They are tested by `tests/test_mocks.py`, each test against a real running Twin, including a Twin in signed mode.

## Test it

```
python -m pytest
```

The tests start a real Twin on a free port. They cover the generator, the settings, the per-caller keys, the hidden
scenario tool, `actuate` (token gate, idempotency, caps, signed and unsigned tokens), the clock, the sensor model (including a leak test: the true value never leaves the Twin) and the live feed.

## Generate the city alone

```
python -m twin.generator --out generated
```

Writes `generated/topology.json` (nodes) and `generated/layout.json` (zones and roads only, no nodes). The same seed
always gives the same city. Change the seed with `TWIN_SEED=7` or in `config/twin.yaml`.

## Real-time clock (27 Nov)

By default the simulated clock starts on a fixed date (5 Oct 2026, 08:00 UTC), so a seeded run repeats exactly, timestamps
included. A partner that checks freshness against its own clock, or signs tokens with the real time, refuses that: the
readings look weeks old and its tokens look dated in the future (`TOKEN_INVALID`). For a joint run start the Twin on real time:

```
TWIN_CLOCK_START=now python -m twin        # or set  clock.start: now  in config/twin.yaml
```

Tick 0 is then the moment of launch and one tick is one real second, so readings, tokens and logs carry the real date and time.
A scenario `reset` starts the new run at the real time of the reset, not at the launch time. The sensor values do not
change: they depend only on the seed and the tick, so the same run gives the same numbers either way. Keep `clock.speed` at 1.0
and `clock.autorun` on, otherwise the clock drifts away from real time (the Twin logs a warning at startup). `clock.start` accepts a
fixed UTC time or the word `now` and nothing else: anything else stops the Twin at startup with a message that says what to fix.

## History storage (13 Oct)

The Twin can keep a history of what happened: every reading the live feed showed (the reported value, never the true
one) and every run-log line. It is for asking later ("what did WAT-01 report between tick 100 and 200?"). The run log
files (R2) are written either way. This is an addition, not a replacement.

| Setting in `config/twin.yaml` | What happens |
|---|---|
| `storage.history: memory` (default) | History lives in memory and is gone when the Twin stops. Nothing to install. Use this for the demo and for any machine without a database |
| `storage.history: timescale` | History goes to TimescaleDB. The connection string comes from the environment variable `TWIN_TIMESCALE_DSN` (put it in `twin/.env`, never in the config file) |

How it behaves:
* A background thread writes in batches, so a slow database never slows the clock, the feed or the tools.
* If the database is down, the Twin keeps running. Rows wait in memory (at most `queue_max`, then the oldest are dropped and counted) and are sent again when the database is back. Sending twice is safe: the database skips rows it already has.
* `/health` shows `history`: backend, healthy or not, and counts of rows written, waiting and dropped. No error text, because it can contain host names.
* Setting `timescale` without the environment variable stops the start with a message that says what to set.

Start a TimescaleDB for development (needs Docker; the tag is pinned, never use `latest`):

```
docker run -d --name twin-history -p 5432:5432 -e POSTGRES_USER=twin -e POSTGRES_PASSWORD=twin-dev-password \
  -e POSTGRES_DB=twin timescale/timescaledb:2.26.1-pg17
```

then in `twin/.env`: `TWIN_TIMESCALE_DSN=postgresql://twin:twin-dev-password@127.0.0.1:5432/twin`, and set
`storage.history: timescale`. The Twin creates its two tables (`readings`, `events`) on first connect.

**What is and is not verified.** The tests ran against plain PostgreSQL 16. The TimescaleDB-only step (turning
`readings` into a hypertable, a table cut into time chunks) runs only when the extension exists and has NOT been run
by us yet. On a real TimescaleDB the Twin logs nothing special if it worked. Check it once with
`docker exec twin-history psql -U twin -d twin -c "select hypertable_name from timescaledb_information.hypertables"`
(it must list `readings`). Run the database tests with
`TWIN_TEST_PG_DSN=postgresql://twin:twin-dev-password@127.0.0.1:5432/twin python -m pytest tests/test_storage.py`.

## Action state in Redis (14 Oct)

`actuate` must remember two things: which tokens were already **used** (a token works once) and the **first answer** to
each idempotency key. If the Twin forgets them on a restart, an old token can be replayed. Redis is a fast key-value
store that runs as its own program and keeps its data when the Twin stops. This is an addition of ours (Redis is not
in the challenge spec), and it is optional.

| Setting in `config/twin.yaml` | What happens |
|---|---|
| `storage.state: memory` (default) | Used tokens and answers live in the Twin's memory and are gone on a restart. Nothing to install. Use this for the demo unless you need the restart protection |
| `storage.state: redis` | They go to Redis. The address comes from the environment variable `TWIN_REDIS_URL` (in `twin/.env`) |

How it behaves:
* **Fail safe.** If Redis cannot be reached, `actuate` refuses the request with the code `STATE_UNAVAILABLE`. It never lets a token through because it could not check. Nothing changes, and the same request works when Redis is back. `/health` shows `action_state` (`ok: false` while it is down).
* **Spending a token and storing its answer happen in one step** (a small Lua script that runs inside Redis). Either both are saved or neither, so a crash cannot leave a spent token with no answer.
* **Keys expire** after `state_ttl_seconds` (default one day), so Redis does not fill up.
* **Action numbers (`ac-00001`...) keep counting after a restart**, because the counter lives in Redis too.
* A Redis that is down at start does not stop the Twin. A missing `TWIN_REDIS_URL` does, with a message.

**What Redis does NOT keep (that would be option B, only if time is left):** the commanded actuator state (what each
valve or switch was last told to do) and the containment state (which devices are isolated or quarantined). After a
restart those are empty again.

Start a Redis for development (needs Docker; the tag is pinned, never use `latest`):

```
docker run -d --name twin-state -p 6379:6379 redis:7.4-alpine
```

then in `twin/.env`: `TWIN_REDIS_URL=redis://127.0.0.1:6379/0`, and set `storage.state: redis`. Run the Redis tests with
`TWIN_TEST_REDIS_URL=redis://127.0.0.1:6379/15 python -m pytest tests/test_action_state.py`.
**Verified:** the tests ran against Redis 7.0 (installed with apt), plus a live run with real processes (hard kill of the
Twin, token replay refused, Redis stopped and restarted). The Docker image tag above was NOT run by us.

## GPS positions (12 Oct)

Every node has a fixed `lat` and `lon` (WGS84 degrees, 5 decimals, about 1 m steps), and every reading, corrected
reading and quarantine-lane reading carries the same two numbers. The city is invented, so the anchor is one
arbitrary round-number point: the map centre is 36.0 N, 10.0 E, and 1 map unit (1 canvas pixel) is 5 m on the
ground, so the city is about 9.6 km wide and 5.4 km high. Both numbers are in `config/twin.yaml` under
`generator.geo`. Change them and every lat/lon follows. `topology.json` has a `geo` block that says how the
numbers were made. The maths is in `src/twin/geo.py` (north is up; `distance_m` gives straight-line metres).
This is reference data: no tool and no cap checks distances.

## Where things are

| Path | What |
|---|---|
| `config/twin.yaml` | Every setting: port, seed, sensors and units, actuators, caps, how the city is generated |
| `.env` (made by `python -m twin.make_env`) | The three secrets, one per caller. `.env.example` only holds public placeholders |
| `src/twin/make_env.py` | Writes `.env` with random keys |
| `src/twin/app.py` | The FastAPI app: `/health`, `/events` (live feed), MCP mounted at `/mcp` |
| `src/twin/mcp_server.py` | The MCP tools |
| `src/twin/auth.py` | Who is calling, and who may call what |
| `src/twin/generator.py` | Seeded city generator |
| `src/twin/storage/` | History store: interface, memory and TimescaleDB backends, background writer |
| `src/twin/geo.py` | Map position to GPS, and straight-line distance in metres |
| `src/twin/clock.py`, `sim.py` | The simulated clock (tick to time) and the running simulation (which tick we are at, readings for any tick) |
| `src/twin/actions.py` | `actuate`: request checks, idempotency, token checks, caps, commit. Order of the checks is written at the top of the file |
| `src/twin/tokens.py` | Reads and verifies Guardian's token (unsigned or Ed25519-signed, chosen by config only) |
| `mocks/token_tool.py` | Makes test tokens and key pairs for mocks and tests |
| `src/twin/sensors.py` | Sensor model: true value, and observed value = truth + device bias + noise. Pure functions of seed, device and tick |
| `src/twin/settings.py` | Reads and checks config and secrets, with clear error messages |
| `mocks/` | `mock_brain.py` and `mock_guardian.py` (the stand-ins, see "Stand-ins"), `mock_common.py` (their helpers), `example_client.py` (one-shot caller), `token_tool.py` |
| `tests/` | Automated tests |
| `requirements.txt` | Exact versions we use. `requirements-lock.txt` freezes everything installed, including pulled-in packages |

## What works and what comes next

| Part | State |
|---|---|
| App, MCP at `/mcp`, `/health`, `/events` | Done |
| One key per caller, hidden scenario tool | Done and tested |
| Seeded city (38 nodes, 6 shared, layout file) | Done |
| Sensor model, simulated clock, readings on the live feed, `get_readings`, `get_clock` | Done 6 Oct |
| `actuate` with the trust gate, idempotency, caps, `list_actions` | Done 6 Oct |
| Scenario engine (fake reading, stuck sensor, exact replay) | **Done 7 Oct**; the real jam `real_jam` was added on 3 Nov |
| Scenario trigger scripts and logs (R2) | Phase 1 scripts live in the old repo. Not copied here, to be rebuilt against Triplet D's layers |
| Run log: part file, private file, merge (R2) | **Done 7 Oct**. The format is the Twin's own, Triplet D has not agreed one yet |
| Containment tools (isolate, quarantine, rollback, release) | **Done 7 Oct** |
| Shared log format, dashboard (dark look, node style spec, made-up map) | **Done 7 Oct, restyled 10 Oct** |
| Dry-run preview (`preview_action`) and the `PREVIEW_REQUIRED` rule | **Done 16 Oct** |
| Two-step commit, undo, actuator effects | Planned |
| TimescaleDB history | **Done 12-13 Oct** (real hypertable step not verified) |
| Redis action state (option A: used token IDs, idempotency answers) | **Done 14 Oct** |
| Ed25519 token check | **Built and tested 18 Oct.** Off in the default config so a fresh Twin runs alone; switch on with `tokens.mode: signed` and Guardian's public key |

## Known limits right now

* The real jam does not react to actions: nothing in the city answers a signal change yet. It is the only real incident (no flood, no power surge).
* The log merge does not search the partners' own `run-logs/` folders. See "Known gap" in "The run log" above.
* Wall-clock timestamps are used only for `/health` and the feed's hello and heartbeat. Readings use the simulated clock. With `clock.start: now` the simulated clock follows real time (see "Real-time clock").
* Sensor values wander slowly (waves of 5 to 20 simulated minutes), not through a realistic day. At real speed a daily cycle
  would never be visible in a demo. Incidents come from scenarios, not from the background pattern.
* Nothing changes the city yet: `actuate` stores the commanded value but no sensor reacts to it. Readings are a function of the seed, the tick
  and the scenarios you started (a fault or the real jam); the same seed and the same scenarios give the same run.
* `tokens.mode` is `unsigned` in the default config, with a loud warning at startup, so a fresh Twin accepts our own unsigned test tokens. Signed mode
  (Ed25519, Guardian's `g1` tokens) is built and tested: set `tokens.mode: signed` and `tokens.guardian_public_key` to Guardian's public key, and use it for
  any run with the real Guardian. `tokens.min_score` is empty because nobody has agreed a number.
* `preview_required` is enforced (`actions.preview_enforced: true`). Previews are remembered in memory only, so a restart forgets them and the Brain just previews again. `actions.preview_valid_ticks: 60` was agreed on 16 Oct. Only the Brain and the optional relay may preview. Previews are not written to the run log (no new event type was agreed).
* The action cap is per request. The isolation and rollback pools are cumulative and hold until `release_device` or a new run.
* `list_actions` shows both kinds of limit: `action_cap` on each action, and `isolation_caps` per domain (nodes, and the most that may be isolated or quarantined at once). The isolation numbers are the same as the pools in `get_containment_state`, which also shows how much is in use (16 Oct).
* Used token ids are remembered until they expire, in memory only. A restart forgets them. A restarted Twin starts again at tick 0 with the SAME run id
  (`run-42-001` for seed 42), so a token that was already used and has not expired yet would be accepted a second time. Only a scenario reset
  (8 Oct) creates a new run id. Not a problem for the demo, but do not claim restarts protect against replay.
* A feed reader that falls more than 100 ticks behind skips ahead. The first `readings` event after the jump has a `skipped_ticks` number. Fixed 17 Oct: before, a reader that was stuck while the clock ran lost ticks with no warning (`tests/test_feed_stream.py`).
* Reconnecting to `/events` starts at the current tick. Ticks missed while disconnected are not replayed, and the `Last-Event-ID` header is ignored. Use `get_readings` after a reconnect if you need the latest state.
* `tools/list` shows every tool except the hidden scenario tool to every caller, but `get_capabilities` now lists only the tools the caller can really call.
* `mocks/token_tool.py make` defaults to a 30-second token issued at the clock's start time, so it expires quickly. Pass `--ttl 3600` (or `--now` from `get_clock`). With `clock.start: now`, "the clock's start time" is the real time when you run the tool.
* `ServerMiddleware` in the `mcp` SDK is marked provisional by its authors. We pin `mcp==2.3.0`, so it cannot change
  under us, but upgrading needs a re-test.

## Rules and status (moved here from the Interface Card on 4 Nov, so the card fits one page)

* **Token** (Guardian's permission for this exact action): Guardian's `g1.<payload>.<signature>` (Ed25519) or our unsigned test token. It names the exact `action`, `targets`, `params` and `run_id`, carries a score (0 to 1), lives 1 to 60 s, works once. `list_actions` shows `token_mode`.
* **Order of checks:** valid request, idempotency, token, preview, caps. Same key and same request: the first answer again. `preview_required` actions need a `preview_action` of the same request first.
* **Refusal codes:** `TOKEN_*`, `IDEMPOTENCY_CONFLICT`, `CAP_EXCEEDED`, `DEVICE_QUARANTINED`, `PREVIEW_REQUIRED`, `STATE_UNAVAILABLE` (nothing done, retry), `UNAUTHENTICATED`, `FORBIDDEN`. The full list is in the next section.
* **Caps** count nodes per domain. `actuate` counts a shared node in every domain it belongs to.
* **Messages:** strict JSON out, unknown extra fields ignored. Time is simulated UTC plus `tick`.
* **Log:** `run-logs/<run_id>.twin.jsonl`, merged into `logs/`. Fields: `run_id`, `event_id`, `timestamp`, `tick`, `layer`, `event_type`, `caused_by`, `data`.
* **Implemented:** everything on the card, including the city graph (`get_city_graph`, `get_nearest_nodes`), which is our own extra (not required by the spec).
* **Planned, not built:** two-step commit (`commit_action`) and `get_flagged_readings`. Telecom and Waste were cut on 2 Nov.
* **Relay (bridge to the Guardian), built so far:** the optional `relay` caller, the readings translator and the sender (`src/twin/relay/`, settings in `config/relay.yaml`). The sender reads the Twin's latest readings, converts them into the Guardian's signed envelopes at his intervals (cameras 10 s, water level and flow 5 s) and pushes them to his `/v1/readings`; it reports on `/health` (port 8101). The translator reproduces the worked signature in his card (Interface Card 1.0). **Not built yet:** the door that receives his commands, token signing and containment. Tested against a STAND-IN of his reading door written from his card (`mocks/standin_guardian_door.py`), **never against his real Guardian code**.
  Run it (a joint run needs the real-time clock):
  ```
  python -m twin.make_env --relay-only        # adds TWIN_KEY_RELAY to your .env, nothing else changes
  # TWIN_HMAC_KEY and TWIN_API_KEY: agreed with the Guardian's owner, in the environment or twin/.env
  TWIN_CLOCK_START=now python -m twin         # the Twin
  python -m twin.relay                        # the relay
  python mocks/standin_guardian_door.py --port 8100   # only when his Guardian is not running; prints verdicts marked stand_in
  ```
* **Final:** the dispatch place field is `destination`.

## Error codes and extra detail

**Refusals** (a normal result with `status: "rejected"` and a `code`): `TOKEN_MISSING`, `TOKEN_INVALID`, `TOKEN_WRONG_RUN`, `TOKEN_EXPIRED`, `TOKEN_REUSED`, `TOKEN_MISMATCH`, `TOKEN_SCORE_TOO_LOW`, `IDEMPOTENCY_CONFLICT`, `PREVIEW_REQUIRED`, `CAP_EXCEEDED`, `DEVICE_QUARANTINED`. Containment refusals: `CAP_EXCEEDED`, `NO_TRUSTED_VALUE`.

**Errors for a wrong request** (the call fails, text `CODE: message`): `UNKNOWN_ACTION`, `UNKNOWN_NODE`, `INVALID_TARGETS`, `INVALID_PARAMS`, `INVALID_IDEMPOTENCY_KEY`, `PREVIEW_NOT_AVAILABLE` (preview of an action that has no preview). Containment: `UNKNOWN_DEVICE`, `INVALID_DEVICE_IDS`, `INVALID_REASON`, `UNKNOWN_READING`, `READING_NOT_PUBLISHED`. Feed without a key: HTTP 401, wrong caller 403.

**Token payload in full:** `iss` "guardian", `aud` "twin", `jti` (unique, single use), `run_id`, `iat`, `exp` (both in simulated time, issue them from `get_clock`, not your wall clock), `action`, `targets`, `params`, `score`.

**Containment rules:** a device is one sensor at one node. `isolate_sensor` removes the device's readings from the feed and from `get_readings` from the current tick on. `quarantine_device` does the same, and an `actuate` aimed at that node is refused with `DEVICE_QUARANTINED` (token not spent, the command is recorded in the quarantine lane). `rollback_reading` returns the last value the sensor reported that was not already known bad and never uses the true value. The feed is not rewritten. Isolate and quarantine share one cap pool, rollback has its own. Repeating isolate or quarantine is harmless, `release_device` frees the slots. `release_device`, `get_containment_state` and `get_quarantine_lane` are our additions, not in the spec.

**Units:** congestion 0-100 %, water cm above the sensor's own zero, power kW, PM2.5 ug/m3. `channel` is set only for sensors split by type (`emergency_calls`: accident, fire, flood, medical; `units_free`: police, ambulance, fire). A reading's `timestamp` may be a few ms off its tick.

**Details cut from the Interface Card (v10 to v11, 4 Nov, so it fits one page):**
* `get_capabilities` is the Twin's capabilities tool. Its `features` list token formats and mode, preview, sensors and what is not built.
* `get_city_graph` (`include_matrix`?, `include_roads`?) returns 38 nodes (GPS, zone, domains, sensors, actions with risk), 67 links (`distance_m`, `bearing_a_to_b_deg`, `kind`), zones, roads and `distance_matrix_m` between every pair in `node_order`. The distances are straight lines, not along roads or pipes, and fixed for the run. `get_nearest_nodes` takes `node_id`, `domain`?, `role`?, `limit`? (1 to 50, default 5) and refuses with `UNKNOWN_NODE`, `UNKNOWN_ROLE` or `BAD_LIMIT`.
* `lat`/`lon` are the node's GPS (WGS84 degrees, 5 decimals, fixed for the run). The city is invented and the anchor point is arbitrary. Nothing in the Twin checks the distances.
* Tokens: Guardian's `g1.<payload>.<signature>` is always signed (claims `token_id`, `trust_score`, `idempotency_key`, times in seconds); a `g1` token with an `idempotency_key` only works with that same key. Our own `header.payload.signature` uses `jti` and `score`. Both need `iss` guardian, `aud` twin, `run_id`, `exp`, `action`, `targets`, `params`; lifetime 1 to 60 s, score 0 to 1, single use. Times use the Twin's clock (`get_clock`); at real speed 1 tick = 1 s.
* Previews: an action with `preview_required` needs a `preview_action` of exactly the same request first (valid 60 ticks, used up by one commit). A token is spent only on a commit.
* No key gives `UNAUTHENTICATED`, a wrong caller `FORBIDDEN`. A malformed request fails as `CODE: message`. Messages are UTF-8, snake_case, time is simulated UTC (RFC 3339) plus `tick`; unknown `params` are refused. A run has 120 readings per tick.
* Log timeline links: a verdict's `caused_by` is the `reading_id`, Guardian's approval has `data.token_id`, the Brain's decision has `data.idempotency_key`. The `wall` field is the real time of an event.

**Planned (from the old card):** undo and emergency events with a transcript (neither built; `congestion_index` is built since 23 Oct).

## Brain link (optional)

Sends the Twin's readings to the City Brain's broker (MQTT over TLS, sealed envelopes). Nothing in the Twin needs it; the Twin and the relay run without it.

1. Copy by hand from the Brain's `secrets/` folder into `twin/secrets/` (git-ignored, never commit): `ca.crt`, `twin-password.txt`, `keys/twin-brain.key`, `keys/twin-guardian.key`. Paths and the broker address are in `config/brainlink.yaml`.
2. Install the one extra package: `python -m pip install -r requirements-brainlink.txt`.
3. Start the Twin on the live clock: `TWIN_CLOCK_START=now python -m twin`. The link refuses to start otherwise, because the Brain refuses readings older than 10 s.
4. From `twin/`, with `TWIN_KEY_CITY_BRAIN` in the environment or in `.env`: `python -m twin.brainlink`. It prints one status line every 10 s and says "offline" to the Brain on Ctrl+C.

What is sent: water level, average speed, vehicle count, load, PM2.5, CO and temperature, with provisional limits that are ours (`config/brainlink.yaml`). Not sent: congestion index, flow rate, voltage, calls, units free, and no valves (`include_actuators: false`), so the Brain cannot act on the Twin through this link yet.
