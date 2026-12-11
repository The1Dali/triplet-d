# Guardian gate and the real language model, all three real layers, 11 December 2026 (evening)

Root `docker-compose.yml` from `main` at `628405e` (includes the Guardian's jam fix, pull request 40), the Brain from
branch `brain-guardian-gate`, and the **real language model** (`qwen2.5-coder:7b` on a Colab T4, reached over
Tailscale, overlays `docker,remote-llm`). Local changes for this machine only: the broker's host port was 18883, and
the Brain ran without `--mock-llm`. Scenario scripts: the Twin team's `scenarios/twin_real_jam.py` and
`scenarios/twin_fake_reading.py`, unchanged. Times are UTC. Each folder holds the Twin's events (no readings), the
Guardian's audit (no per-reading lines) and the Brain's module logs (no LLM prompts), cut to the window. No keys or
passwords are in these files (checked against every secret value).

| Folder | Gate | What ran | Result |
|---|---|---|---|
| `a1-jam-gate-off` | off | real jam, 3 min after a fresh start | **4 incidents, 4 commands, all carried out by the Twin, 3 effects confirmed** |
| `a2-fake-reading-gate-off` | off | forged WAT-01 = 180 cm | **caught by the Guardian, cut; the Brain did nothing** |
| `b1-jam-gate-on` | **on** | real jam | **every command asked the Guardian first; all 5 refused; nothing reached the Twin** |
| `b2-fake-reading-gate-on` | on | forged WAT-01 | no incident, no command |

## Run A: gate off (the Brain sends commands as before)

- **Guardian (PR 40):** the jammed camera at SH-05 is now `suspect` ("neighbour corroboration pending"), not cut.
  All other verdicts trusted.
- **Brain:** four jam incidents (centre, university, north-hills, old-town), four commands:

| Command | Decided by | Twin | Effect |
|---|---|---|---|
| `trf-06-signal` priority | the real model (4.9 s) | `set_signal_plan` TRF-06 committed | speed 24.4 -> 27.4 km/h |
| `sh-05-signal` priority | rules (model timed out) | `set_signal_plan` SH-05 committed | speed 7.3 -> 10.4 km/h |
| `unit-police-01` dispatch north-hills | rules (8 s budget used) | `dispatch` EMG-05 committed | not measured |
| `trf-05-signal` priority | rules (model timed out) | `set_signal_plan` TRF-05 committed | speed 35.4 -> 38.7 km/h |

- **Real model:** 6 of 6 benchmark answers correct just before (median 4.5 s). In the jam, four incidents opened
  within 9 s; the model answers one at a time, so one decision came from it in time and the other three from the
  rules (the designed fallback after 8 s).
- **Forged reading:** untrusted at 20:19:20.006 (score 0.2), cut on the Twin at 20:19:20.030; the Brain rejected the
  evidence; no incident, no command.

## Run B: gate on (`TWIN_BRIDGE_GUARDIAN_GATE=true`)

For each command the Twin bridge asked the Guardian for a verdict on the sensor behind the decision
(`POST /v1/verdicts/request`, a real `verdict-...` id came back), then `POST /v1/actuator-calls` with the Brain's
names, that `trust_ref`, the Guardian zone and the incident id. The Guardian answered `422 schema_invalid` for all
five (sh-05-signal, two police units, trf-06-signal, trf-05-signal): its `main` does not accept the Brain's action
names yet (its name adapter, pull request 45, is not wired). The bridge acked each one `rejected`
(`guardian_blocked: guardian_http_422, schema_invalid`) and the Twin's log shows **no action** in this run. This is
the first time this route ran between the real layers, and it fails closed as designed.

Also seen: restarting the Brain with the new setting restarted the Twin and the relay too. At that restart the
Guardian judged about 20 sensors `untrusted` (`replay`), cut SH-01, SH-04, WAT-01 and TRF-02, and raised
`compromised_twin`. This is the Guardian's reset behaviour seen before, here after a Twin container restart.

## What is still missing for full integration

On the Guardian's side (its team's code): accept the Brain's action names through its adapter (pull request 45),
list the real Twin's actuators, map the dispatch of units, and answer `approved` (the Brain carries the command
out; the Twin lets only the Brain and the relay call `actuate`). With that, run B should show approved commands for
the trusted neighbours and a blocked one for a cut sensor.
