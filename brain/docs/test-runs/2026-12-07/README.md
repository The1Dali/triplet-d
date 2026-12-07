# Live runs against the real Twin, 7 December 2026

Brain with the mock Guardian and the mock LLM, real Twin (`twin/`, seed 42, city fingerprint a4e54d8a96b3),
broker from `brain/docker-compose.yml`. Times are UTC. Each folder holds the checks' output and the Brain's
module logs cut to that run's window (`input`, `detection`, `output`, `scoring`, `twin-bridge`; the LLM log is left
out: mock LLM, full prompts). No keys or passwords are in these files (checked against every secret value).

| Folder | Window (UTC) | Setup | Result |
|---|---|---|---|
| `1-bridge-live` | 11:29–11:38 | Brain + our twin bridge (full mode), Twin on its simulated clock | 17/17 |
| `2-pr8-link` | 11:41–11:50 | Brain without our bridge + the Twin team's Brain link (PR #8, before its fixes), Twin with `TWIN_CLOCK_START=now` | 11/15 |
| `3-bridge-commands-only` | 12:00:30–12:01:30 | PR #8 link + our bridge in `commands_only`, one hand-signed `priority` command to `trf-04-signal` | command committed by the Twin; ack refused by the Brain (`actuator trf-04-signal not declared`: the link declares no actuators) |
| `4-bridge-runner` | 12:02–12:10 | Brain + our bridge, `tools/real_twin_check.py` with the Twin restart | 18/18 |
| `5-docker-runner` | 12:16–12:24 | Brain in Docker + our bridge, runner inside the container (no restart check) | 14/14 |

Runs 1 and 2 used an earlier copy of the runner, before it became `tools/real_twin_check.py`: same scenarios and
parameters, without the "the Brain still gets the other readings" replay check.

**Run 2, what to look for.**
- `pr8-brainlink.log`: the link's status lines.
  - `stale blocked` goes from 0 to 56 during the replay (Twin ticks 255–293).
  - At the end there is the traceback when the Twin stops (`brainlink/__main__.py:76` → `relay/twin_reader.py:38`, `ConnectError`).
- `input.jsonl`: the `input_stats` lines show the Brain's input going from 76.8 to 34.1 messages per second during the replay.
- `detection.jsonl`: during the jam, `sensor_abnormal` for `trf-01-avg-speed` and `trf-04-avg-speed`, but no `incident_opened`, because there is no congestion index.

**Reading the logs.** One JSON object per line: `ts`, `module`, `event`, then fields. Useful events:
- `input`: `city_description_loaded`, `layer_status`, `message_rejected`, `input_stats`
- `detection`: `sensor_abnormal`, `incident_opened`
- `output`: `command_sent`, `command_acknowledged`, `effect_confirmed`
- `twin-bridge`: `city_loaded`, `command_received`, `command_ack`, `twin_unreachable`
