# Twin: Interface Card (v17, 11 Dec 2026)

The Twin is the simulated city: it sends readings and receives actuator commands. **Tested with: Python 3.12.14 and `mcp` 2.3.0.**

## Connect and authenticate
* MCP over HTTP, protocol `2026-07-28`: `http://<twin-host>:8000/mcp`; live feed `GET /events` (SSE); `GET /health` needs no key.
* `Authorization: Bearer <key>` per caller: `city_brain`, `guardian`, hidden `scenario`, optional `relay` when `TWIN_KEY_RELAY` is set. Keys live in the Twin's `.env`, never in the repo: `TWIN_KEY_CITY_BRAIN`, `TWIN_KEY_GUARDIAN`, `TWIN_KEY_SCENARIO`.
* Time: each reading has a UTC `timestamp` (RFC 3339, milliseconds) and `tick`; default start 5 Oct 2026, or `TWIN_CLOCK_START=now` for tick 0 at launch, one tick per real second.
* Addresses live in `config/twin.yaml`, `config/relay.yaml` and `config/brainlink.yaml`, not code.
* Reaching it from another machine: it listens on `127.0.0.1` only (`server.host` in `config/twin.yaml`), and it answers HTTP 421 to any Host name except localhost unless `TWIN_MCP_ALLOWED_HOSTS` lists it (comma separated, e.g. `twin:*`).

## What it receives (tools)
**Tools.** `get_capabilities` (any; identity, allowed tools); `list_nodes`, `get_city_graph`, `get_nearest_nodes` (Brain, Guardian); `get_readings`, `get_clock`, `list_actions` (Brain, Guardian, relay; readings, run/tick, actions and caps); `preview_action`, `actuate` (Brain, relay; dry run, then token-gated commit); `isolate_sensor`, `quarantine_device` (Guardian, relay; `device_ids` and optional `reason`), `release_device` (Guardian, relay; `device_ids`), `rollback_reading` (Guardian; `reading_ids`), `get_containment_state`, `get_quarantine_lane` (Guardian; containment); `run_scenario` (scenario key; `fake_reading`, `stuck_sensor`, `replay_exact`, `real_jam`, `list`, `stop`, `reset`).

**The `token` for `actuate`.** One per action, at most 60 seconds of Twin time, works once (spent only on commit). `g1.<payload>.<signature>`: base64url JSON payload (`v`, `iss`, `aud`, `token_id`, `run_id`, `iat`, `exp`, `action`, `targets`, `params`, `trust_score` 0 to 1, optional `idempotency_key`); Ed25519 over `g1.<payload>`, checked with `tokens.guardian_public_key`. `preview_required` actions need a `preview_action` first (60 ticks), else `PREVIEW_REQUIRED`.

## Units (as sent in each reading)
`vehicle_count` cars/min, `avg_speed` km/h, `congestion_index` percent (0 to 100), `water_level` cm, `flow_rate` L/s, `load_kw` kW, `voltage_v` V, `pm25` ug/m3, `co_ppm` ppm, `temperature_c` C, `emergency_calls` calls/min, `units_free` units.

## What it sends (one real example each)
Reading in the feed (`null` = none; `lat`/`lon` = node GPS):
```json
{"run_id": "run-42-001", "reading_id": "rd0000007-TRF-01.avg_speed", "tick": 7, "timestamp": "2026-10-05T08:00:07.071Z",
 "node_id": "TRF-01", "device_id": "TRF-01.avg_speed", "sensor": "avg_speed", "channel": null, "value": 35.6, "unit": "km/h",
 "lat": 35.98748, "lon": 9.96593}
```
After a matching `preview_action`, `actuate` with `{"action": "set_valve_position", "targets": ["WAT-01"], "params": {"position": 40}, "token": "...", "idempotency_key": "demo-1"}` returns:
```json
{"status": "committed", "action": "set_valve_position", "targets": ["WAT-01"], "params": {"position": 40.0}, "action_id": "ac-00001", "code": null, "replayed": false}
```
A refusal is normal: `{"status": "rejected", "code": "CAP_EXCEEDED"}`. `isolate_sensor` with `{"device_ids": ["WAT-02.water_level"]}` returns `{"status": "applied", "changed": ["WAT-02.water_level"]}`.

## Relay toward the Guardian (port 8101)
* **Sends:** signed readings to the Guardian's `/v1/readings`; cameras every 10 s, water level and flow every 5 s. Example: `{"contract_version":"1.0","sensor_id":"wl-wat-04","sensor_type":"water_level","zone_id":"zone-07","timestamp":"2026-11-02T14:03:18Z","sequence_no":4821,"value":{"level_m":1.2},"sequence_reset":false,"hmac":"<64 hex>"}`.
* **Receives:** containment orders at `POST /tools/{action}` with header `X-API-Key` equal to `TWIN_TOOLS_API_KEY` (unset or empty: 503). Example: `{"actuator_id":"wl-wat-01","action":"isolate_sensor","justification":"guardian: zscore_outlier"}`. Actions `isolate_sensor`, `quarantine_device`, `clear_quarantine` (runs `release_device`); others 404. 401 wrong/missing key, 422 unknown sensor, 400 bad JSON. A refused order returns 200, refusal in `status`. A camera id covers three devices; a water level/flow id covers one.
* **Authenticates:** readings carry an HMAC-SHA256 signature from `TWIN_HMAC_KEY`; calls to the Guardian carry `X-API-Key` = `TWIN_API_KEY`; relay logs in to the Twin with `TWIN_KEY_RELAY`.
* **Repoint:** `config/relay.yaml` (`guardian.url`, `twin.url`, `server` port, `zones`, `sensor_ids`, `intervals_seconds`); key names above.

## Brain link (optional)
* **Sends:** readings over MQTT/TLS to `city/{zone}/sensor/{type}/{sensor_id}`, plus retained `twin/meta` and `twin/status` (`online`/`offline`). Example: topic `city/port/sensor/water_level/wat-02-water-level`, body `{"id":"twin-000182","timestamp":"2026-11-14T10:22:03.120Z","source":"twin","correlation_id":"rd-WAT-02.water_level","seq":3,"sensor_id":"wat-02-water-level","zone_id":"port","type":"water_level","value":1.8,"unit":"m","origin":"simulated"}` (seal field omitted: `hmacs`).
* **Receives:** nothing; no commands.
* **Authenticates:** TLS 1.2+ with CA and host name checked; broker login `twin` with the password in `secrets/twin-password.txt`; each envelope is HMAC-SHA256 sealed with shared keys `secrets/keys/twin-brain.key` and `twin-guardian.key`.
* **Repoint:** `config/brainlink.yaml` (`broker.host`, `broker.port`, `ca_file`, `username`, `password_file`, `client_id`, `twin.url`, `keys`, `zones`, `sensors`). Set `TWIN_CLOCK_START=now`.

**Rules** (refusal codes, caps, log, what is built): `README.md`, "Rules and status".
