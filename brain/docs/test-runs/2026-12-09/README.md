# Live runs with the real Guardian, 9 December 2026

Real Twin (`twin/`, seed 42, `TWIN_CLOCK_START=now`) → the Twin team's relay (`python -m twin.relay`,
`twin/config/relay.yaml`) → **the real Guardian** (`guardian/` as merged in #17, run unchanged from a separate
install, throwaway test keys) → our guardian bridge (#24) → the Brain with our twin bridge (full mode), mock LLM.
Started with `python run.py --real-twin --real-guardian --mock-llm`. Runner: `tools/real_twin_check.py` without
the restart check (the relay is not in the restart commands). Times are UTC.

Each folder holds:
- **The runner's output:** `checks.txt`.
- **The Brain's module logs** cut to that run's window: `input`, `detection`, `output`, `scoring`, `twin-bridge`, `guardian-bridge`.
- **The Guardian's audit log** for the same window: `guardian-audit.jsonl`. Its `reading` events (one per relay reading, about 1,900 per run) are left out for size; every `verdict`, `alert`, `containment`, `error` and `system` event is kept.

No keys or passwords are in these files (checked against every secret value and the test keys).

| Folder | Window (UTC) | Brain | Result |
|---|---|---|---|
| `1-real-guardian-first-s8` | 12:14:30–12:21:30 | #24 before its last change: S8 accepted a `trusted` verdict from before the incident | 10/15 |
| `2-real-guardian-s8` | 12:23:50–12:30:30 | #24 as merged: S8 needs a `trusted` verdict that arrived after the incident started | **11/15** |

In both runs, the 4 failures are the real jam at TRF-01, judged as spoofing by the Guardian (see below).

**Calm city (both runs).**
- `guardian-audit.jsonl`, run 1: every verdict before the first scenario (12:17:02) is `trusted`. In total: 1,890 `trusted`, 37 `untrusted`.
- Run 2: 1,768 `trusted`, 112 `untrusted`.
  - It started with `cam-trf-04` still isolated from run 1 (`sensor_isolated`) until the Guardian released it at 12:26:01. The Brain was not affected: no incident and no command in the calm phase.
  - After the fake reading, `wl-wat-01` stayed `untrusted` through the stuck-sensor and replay phases (`zscore_outlier`, `sensor_isolated`, 21 verdicts). The fake value seems to linger in the Guardian's statistics after the sensor is released.
- `guardian-bridge.jsonl`: `ws_connected`, `guardian_status` online, `city_known` (93 sensors).

**Fake reading, WAT-01 = 180 cm (organisers' T5).**
- **The Guardian's view** (`guardian-audit.jsonl`): `wl-wat-01` is `untrusted` (`physical_coupling, rate_of_change, zscore_outlier, no_flow_corroboration, no_upstream_level_corroboration`), followed by `isolate_sensor` and a `spoofing` alert.
- **Passed to the Brain** (`guardian-bridge.jsonl`): `guardian_verdict` rejected, `guardian_quarantine` for `wat-01-water-level` (run 1: `guardian_release` at 12:18:38).
- **Run 1, why S8 changed** (`detection.jsonl`, `output.jsonl`):
  - 12:17:05: the flood opens, 1 s before the Guardian's verdict (12:17:06).
  - The valves are refused by S3, but `priority` goes to trf-01 and trf-07 on the calm `trusted` verdict from before.
- **Run 2:** no flood incident and no command. The verdict came first, and S8 would have held any action until a verdict from after the incident started.

**Real jam at TRF-01 (a real incident, no attack).**
- `guardian-audit.jsonl`:
  - `cam-trf-01`, `cam-trf-04` and `cam-trf-07` are `untrusted`: `zscore_outlier`, `no_neighbour_congestion_corroboration`, and in run 1 also `sensor_environment_mismatch`.
  - `isolate_sensor` for each, and `coordinated_spoofing` in `zone-dip-1-2` (the real `industrial`).
- `guardian-bridge.jsonl`: `guardian_quarantine` for the three cameras' Brain sensors. The Brain, as it should, opens no jam and sends no command.
- **Cause, Guardian side:** its `config/` still describes the mock city (neighbours, zone types). Details and the real adjacency table are on #17.

**Guardian `error` events.** `twin isolate_sensor ... failed; enforced locally only`: the Guardian sends containment to the Twin through the relay, whose command side is not built. The isolation holds inside the Guardian only.

**Reading the logs.** One JSON object per line.
- Brain logs: `ts`, `module`, `event`. Guardian audit: `ts`, `type`, `sensor_id`, `zone_id`, `summary`, `data`.
- `guardian-bridge`: `guardian_verdict` (non-trusted only), `guardian_quarantine` / `guardian_release`, `guardian_alert`, `guardian_status`.
- `output`: `command_sent`, `action_refused`, `action_held`.
