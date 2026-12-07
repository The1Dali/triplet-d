# Twin: Interface Card (v15, 6 Dec 2026)

The Twin is the simulated city: it sends readings and receives actuator commands. It calls no other layer. **Tested with: Python 3.12.14 and `mcp` 2.3.0.**

## Connect and authenticate
* MCP over HTTP, protocol `2026-07-28`: `http://<twin-host>:8000/mcp`. Live feed (SSE, needs a key): `GET /events` (`hello`, a `readings` event per tick, `heartbeat`). `GET /health` needs no key.
* `Authorization: Bearer <key>` on every call, one key per caller: `city_brain`, `guardian`, a hidden `scenario` key, and an optional `relay` key for a bridge acting for the Guardian (on only when `TWIN_KEY_RELAY` is set). Keys live in the Twin's `.env`, never in the repo: `TWIN_KEY_CITY_BRAIN`, `TWIN_KEY_GUARDIAN`, `TWIN_KEY_SCENARIO`. `python -m twin.make_env` writes random values.
* Time: every reading has a UTC `timestamp` (RFC 3339, milliseconds) and a `tick`. By default the clock starts on a fixed date (5 Oct 2026). For a joint run set `TWIN_CLOCK_START=now`: tick 0 is the real launch time, one tick per real second.
* Pointing at another partner: addresses are settings in config files, never hard-coded. Twin: `config/twin.yaml` (`server` host and port, `dashboard.sources` log folders). Brain link: `config/brainlink.yaml` (`broker` address, `twin.url`, key file paths). Guardian relay: `config/relay.yaml`.

## What it receives (tools)
| Tool | Caller | Input | Returns |
|---|---|---|---|
| `get_capabilities` | any | none | versions, who you are, tools you may call, `features` |
| `list_nodes`, `get_city_graph`, `get_nearest_nodes` | Brain, Guardian | `domain`?, `node_id` | nodes (GPS, sensors, actuators, neighbours); city graph; nearest nodes |
| `get_readings`, `get_clock`, `list_actions` | Brain, Guardian, relay | optional filters | latest readings; `run_id`, `tick`; actions with `risk`, `action_cap`, `isolation_caps` |
| `preview_action` | Brain, relay | `action`, `targets`, `params` | dry-run: old and new value, `would_pass_checks`. Changes nothing, no token |
| `actuate` | Brain, relay | `action`, `targets`, `params`, `token`, `idempotency_key` | `committed` or `rejected`, `code` |
| `isolate_sensor`, `quarantine_device`, `release_device` | Guardian | `device_ids`, `reason`? | `applied` or `rejected`, `changed` |
| `rollback_reading` | Guardian | `reading_ids` | corrections (`corrected: true`, never the true value) |
| `get_containment_state`, `get_quarantine_lane` | Brain, Guardian | none | cut-off devices, cap use, held commands |
| `run_scenario` | `scenario` key | `name`, `params`? | names: `fake_reading`, `stuck_sensor`, `replay_exact`, `real_jam`, `list`, `stop`, `reset` |

**The `token` for `actuate`.** The Guardian issues one token per action. It lives at most 60 seconds of Twin time and works once (spent only when the action commits). Format `g1.<payload>.<signature>`: the payload is base64url JSON: `v` (1), `iss` (`guardian`), `aud` (`twin`), `token_id`, `run_id`, `iat`, `exp` (seconds since 1970 on the Twin's clock), `action`, `targets`, `params`, `trust_score` (0 to 1) and `idempotency_key` (if present it must equal the call's key). The signature is Ed25519 over `g1.<payload>`, checked with `tokens.guardian_public_key` (Guardian's or relay's). Actions marked `preview_required` in `list_actions` (valve, grid switch) need a `preview_action` of the same request first (valid 60 ticks), else `PREVIEW_REQUIRED`.

## Units (as sent in each reading)
`vehicle_count` cars/min, `avg_speed` km/h, `congestion_index` percent (0 to 100), `water_level` cm, `flow_rate` L/s, `load_kw` kW, `voltage_v` V, `pm25` ug/m3, `co_ppm` ppm, `temperature_c` C, `emergency_calls` calls/min, `units_free` units.

## What it sends (one real example each)
Reading in the feed (`value` is what the sensor reports, `null` = none; `lat`/`lon` = node GPS):
```json
{"run_id": "run-42-001", "reading_id": "rd0000007-TRF-01.avg_speed", "tick": 7, "timestamp": "2026-10-05T08:00:07.071Z",
 "node_id": "TRF-01", "device_id": "TRF-01.avg_speed", "sensor": "avg_speed", "channel": null, "value": 35.6, "unit": "km/h",
 "lat": 35.98748, "lon": 9.96593}
```
After a `preview_action` of the same request, `actuate` with `{"action": "set_valve_position", "targets": ["WAT-01"], "params": {"position": 40}, "token": "...", "idempotency_key": "demo-1"}` returns:
```json
{"status": "committed", "action": "set_valve_position", "targets": ["WAT-01"], "params": {"position": 40.0}, "action_id": "ac-00001", "code": null, "replayed": false}
```
A refusal is a normal result, not a crash (three valves, water cap is 2):
```json
{"status": "rejected", "code": "CAP_EXCEEDED", "details": {"pool": "action", "domain": "water", "cap": 2, "in_use": 0, "requested": 3, "remaining": 2}}
```
`isolate_sensor` with `{"device_ids": ["WAT-02.water_level"]}` returns `{"status": "applied", "changed": ["WAT-02.water_level"]}`.

**Rules** (refusal codes, caps, log, what is built): `README.md`, "Rules and status".
