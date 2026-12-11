# Real traffic jam with all three real layers, 11 December 2026

The root `docker-compose.yml` from `main` (real Twin, real Guardian, the Twin team's relay, broker, the Brain with its
**mock** language model), started from scratch (fresh Guardian database) and left to run 3 minutes before the first
scenario. Only change for this machine: the broker's host port was 18883 instead of 8883 (another broker held 8883;
the containers talk on the compose network, unchanged). Scenario scripts: the Twin team's `scenarios/twin_real_jam.py`
and `scenarios/twin_fake_reading.py`, unchanged (default jam: 10-tick ramp, 40 held, 10 fade). Times are UTC.

| Folder | Window | Brain | Result |
|---|---|---|---|
| `0-jam-before-fix` | 15:11:55–15:13:20 | `main` | **No incident, no command.** |
| `1-jam-fixed` | 15:18:50–15:20:10 | this branch | **3 incidents, 3 commands, all acknowledged, 2 effects confirmed** |
| `2-jam-fixed-again` | 15:20:15–15:21:22 | this branch | **Same as run 1** |
| `3-fake-reading-check` | 15:21:24–15:22:20 | this branch | **Forged WAT-01 still caught; no incident, no command** |

Each folder holds `twin.jsonl` (the Twin's run events without readings), `guardian-audit.jsonl` (the Guardian's
audit without its per-reading lines) and `brain-<module>.jsonl` (the Brain's module logs, without the LLM prompts),
all cut to the window. No keys or passwords are in these files (checked against every secret value).

## What the jam is

The Twin's `real_jam` starts at SH-05 (centre) and, on purpose, spreads to the linked nodes SH-06 (old_town), TRF-02 and
TRF-08 (north_hills) and TRF-06 (university) (`twin.jsonl`, scenario `started`, `affected_nodes`).

## Run 0, before the fix: why nothing happened

- **Guardian** (`guardian-audit.jsonl`): `cam-sh-05` untrusted at 15:12:11.474 (score 0.2, `rate_of_change`,
  `no_neighbour_congestion_corroboration`), `isolate_sensor` applied by the Twin. Every other verdict trusted.
- **Brain** (`brain-detection.jsonl`): SH-05's evidence rejected. By 15:12:09 the speed was abnormal in 3 of the 6
  zones (centre: SH-05; university: TRF-06; north-hills: TRF-08). That met the city-wide share of the default
  config (0.5, written for the mock's rush hour, scenario B1), so the jam was taken for a city-wide pattern and held
  back for 120 s. No incident.
- A second cause showed in an earlier run (15:01, not saved here): north-hills has traffic nodes but **no traffic
  signal** in the real Twin, and the rule for a jam was "signal priority in the zone". The north-hills jam opened and
  the Brain had nothing to send (`decision_skipped`, "no usable traffic_signal for north-hills").

## The fix (Brain only)

- `config/overlays/real-twin/detection.yaml`: `citywide.fraction: 0.8` (5 of 6 zones). The real Twin has no rush hour.
  The mock city keeps 0.5.
- `config/rules.yaml`: one police unit for a **high** jam when no traffic signal can be used (`only_if_none`). The cap
  for a high jam was already one unit (`scoring.yaml`), and the safety rules still apply (two agreeing sources for a
  dispatch, a fresh trusted verdict).
- Tests: `tests/detection/test_real_jam_citywide.py` replays this jam on the real Twin's city (fails with 0.5, opens
  with 0.8); `tests/scoring/test_rules.py` (police only for a high jam with no usable signal). `pytest -q`: 792 passed.

## Runs 1 and 2, after the fix

The Guardian behaved as in run 0 (SH-05 cut, the neighbours trusted). The Brain never used SH-05 and acted on the
trusted neighbours:

| Zone | Incident | Decision | Command | Twin | Effect |
|---|---|---|---|---|---|
| university | jam, medium (TRF-06) | signal priority | `trf-06-signal` priority | acknowledged, `set_signal_plan` committed | TRF-06 speed 24.4 → 27.4 km/h |
| north-hills | jam, high (TRF-02, TRF-08) | rules: police (no signal in the zone) | `unit-police-01` dispatch | acknowledged, `dispatch` committed | not measured (no effect check for police) |
| old-town | jam, high (SH-06) | signal priority | `trf-05-signal` priority | acknowledged, `set_signal_plan` committed | TRF-05 speed 35.4 → 38.7 km/h |

Run 1 (`1-jam-fixed`): incidents 15:19:22 to 15:19:30, commands 15:19:28 and 15:19:38 (the safety rule 8 waits for a
trusted verdict that arrived after the incident started), all three incidents closed by 15:19:58 when the jam faded.
Run 2 (`2-jam-fixed-again`): the same three incidents and commands, 15:20:47 to 15:21:12. 0 refused messages in both.

## Run 3, the forged reading after the fix

WAT-01 = 180 cm: the Guardian judged it untrusted at 15:21:30.654 and cut it; the Brain rejected the evidence and
sent nothing. The fix does not weaken this case.

## Seen on the Guardian's side (not changed here)

At the Twin reset of run 2 (15:20:18, 80 s after the previous reset at 15:18:58) the Guardian judged every sensor `untrusted`
for one reading (`replay`, score 0.0, 28 sensors) and cut `wl-sh-01` (`rate_of_change`), which stayed isolated into
run 3. The Brain ignored these verdicts and acted only on the trusted ones that followed. The reset of run 1, the first
after a fresh start, gave no such verdicts (one untrusted verdict in the run: the jammed camera).

## Not covered

- The Brain used its mock language model; the jam decisions above are the rules' (north-hills) and the mock model's
  (the two signal decisions, the same actions as the rules).
- The Brain must run a few minutes before the jam: with 11 s between the Brain's start and the jam (15:06, not saved),
  its baselines were not learned yet and nothing opened.
