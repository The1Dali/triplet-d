# Guardian gate, all three real layers, 11 December 2026 (evening)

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
| `c1-jam-guardian-approves` | **on**, Guardian from PR 45 (`399beb3`) | real jam | **all 4 commands approved by the Guardian, carried out by the Twin, 3 effects confirmed** |
| `c2-fake-reading-and-blocked-call` | on, PR 45 | forged WAT-01, then a dispatch backed by it | **cut; the dispatch is blocked, nothing reaches the Twin** |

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

## Run C: gate on, the Guardian's approval (pull request 45 at `399beb3`)

Same stack, the Guardian built from pull request 45 for this run only, the Brain from branch
`brain-gate-guardian-approve` (trust_ref is the target's own checking sensor, a unit's `params.zone_id` in the
Guardian's name). The language model was the mock one: the Colab machine was offline (no Tailscale ping).

| Command | Guardian (`POST /v1/actuator-calls`) | trust_ref sensor, zone | Twin | Effect |
|---|---|---|---|---|
| `sh-05-signal` priority | **approved** | cam-sh-05, zone-03 | `set_signal_plan` SH-05 committed | 7.3 -> 10.4 km/h |
| `unit-police-01` dispatch north-hills | **approved** | trusted camera in zone-dip-1-4 | `dispatch` EMG-05 committed | not measured |
| `trf-06-signal` priority | **approved** | cam-trf-06, zone-dip-2-3 | `set_signal_plan` TRF-06 committed | 25.3 -> 28.6 km/h |
| `trf-05-signal` priority | **approved** | cam-trf-05, zone-08 | `set_signal_plan` TRF-05 committed | 35.4 -> 38.7 km/h |

The Guardian approved each one without forwarding it (its audit: `decision approved set_signal ...`); the Brain
then carried it out. Forged reading: `wl-wat-01` untrusted (0.2) and cut, the Brain did nothing. Then the call the
Brain would have made had it believed that flood was sent to the Guardian as the Brain (fire truck to zone-dip-1-2,
trust_ref = the forged sensor's verdict): **blocked** (`trust_ref_not_trusted`, `trust_ref_expired`,
`sensor_isolated`), and the Twin's log shows no action.

## What is still missing

- Pull request 45 merged, and this branch merged on the Brain side.
- Grid calls stay blocked (`sensor_not_found`): the relay sends no power readings for the Guardian's `pm-` sensors
  (noted by the Guardian team).
- A rerun of run C with the real language model when the Colab machine is back.
