# Live runs against the real Twin, 8 December 2026: the split agreed on #8 / #16

Real Twin (`twin/`, seed 42, `TWIN_CLOCK_START=now`), broker from `brain/docker-compose.yml`, mock Guardian,
Qwen 2.5 Coder 7B (Ollama on a Colab L4 GPU over Tailscale). Runner: `tools/real_twin_check.py` with the Twin restart
(`--twin-stop-cmd` / `--twin-start-cmd`). Times are UTC.

The split, in all three runs:

| Publisher | Sends | Setting |
|---|---|---|
| The Twin team's Brain link (code of #16) | readings, `twin/status` | `publish_city: false` |
| Our twin bridge (code of #18) | `twin/meta`, emergency calls, commands and acks | `publish_city: true`, `publish_readings: false`, `publish_calls: true` |

Each folder holds the runner's output (`checks.txt`) and the Brain's module logs cut to that run's window (`input`,
`detection`, `output`, `scoring`, `twin-bridge`, `llm`). The LLM log is included this time (real model: prompts and
answers). The Twin link's own console output was not kept. No keys or passwords are in these files (checked
against every secret value).

| Folder | Window (UTC) | Brain | Twin link | Result |
|---|---|---|---|---|
| `1-split-main` | 19:28–19:37 | `main` with #18 | #16 | **17/19**: the Twin restart is not seen |
| `2-split-brain-fixes` | 19:45–19:53 | + the first fixes of #20 (Twin silence, remote LLM, jam hysteresis), `BRAIN_CONFIG_OVERLAY=config/overlays/remote-llm` | #16 | **19/19** |
| `3-split-link-patch` | 20:10–20:19 | + all of #20 (also the unit limit and skipped updates) | #16 + the `twin/status` patch (now branch `twin-link-status`) | **19/19** |

**Run 1, what to look for.**
- `input.jsonl`: no `layer_status` for the Twin after 19:28:23. The Twin was stopped at 19:34:42 for 15 s, but the
  link stays connected to the broker, so `twin/status` stays `online` and the Brain never resets detection.
- `detection.jsonl` and `output.jsonl`, 19:35:00 onwards: the restarted city looks abnormal to the Brain. **Six false
  incidents** (floods in industrial, port, north-hills and university; fires in north-hills and old-town) and
  **eleven commands**: valves `sh-03`, `wat-01` and `sh-04` opened, five signals set to `priority`, and three fire
  truck dispatches. This is what a missed Twin restart costs.
- `detection.jsonl`, 19:33:30 to 19:34:17: the jam in `port` opens and closes six times (its speed drop hovers
  around the 30 % threshold), each time with a new `priority` to `trf-04-signal` (`output.jsonl`).
- `llm.jsonl`: `llm_offline` five times ("ollama unreachable (timed out)"): the 2 s health check against a remote
  GPU. Every jam decision is the rules' (`scoring.jsonl`, `"origin": "rules"`, "LLM offline").

**Run 2, what to look for.**
- `input.jsonl`: `layer_status` twin `offline` at 19:51:25 with the reason "no reading for 10 s" (the Brain's own
  silence check), `online` at 19:51:31. No false incident after the restart.
- `llm.jsonl`: one `llm_health_check_failed` is tolerated, the LLM stays online; `scoring.jsonl`: both jams decided by
  the LLM ("LLM proposal in time", 2.7 s and 3.5 s).
- `detection.jsonl`: the `port` jam is one incident for 75 s.
- `llm.jsonl` / `scoring.jsonl`: the LLM sends both police units to the medium `port` jam (fixed in run 3).

**Run 3, what to look for.**
- `input.jsonl`: `layer_status` twin `offline` at 20:17:01 with **no reason**: it is the link's own `twin/status`
  (the patch), not the Brain's silence check; `online` at 20:17:17. The `offline` at 20:10:48 is the retained status
  of the link stopped before this run.
- `llm.jsonl`: the LLM proposes two police units for the medium `port` jam again; `scoring.jsonl`: "dropped dispatch
  unit-police-01 (at most 0 unit(s) for a medium traffic_jam)". Only `priority` to `trf-04-signal` is sent.
- `llm.jsonl`: `llm_update_ignored` for the update that brought nothing new (in run 2 that update timed out).

**Reading the logs.** One JSON object per line: `ts`, `module`, `event`, then fields. Useful events:
- `input`: `layer_status`, `message_rejected`, `input_stats`
- `detection`: `incident_opened`, `incident_closed`
- `output`: `command_sent`, `command_acknowledged`, `effect_confirmed`
- `scoring`: `decision` (`origin`, `why`, `notes`)
- `llm`: `llm_online` / `llm_offline`, `llm_exchange` (prompt and answer), `llm_proposal`, `llm_update_ignored`
