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
| `b1-jam-guardian-approves` | **on**, Guardian from PR 45 (`399beb3`) | real jam | **all 4 commands approved by the Guardian, carried out by the Twin, 3 effects confirmed** |
| `b2-fake-reading-and-blocked-call` | on, PR 45 | forged WAT-01, then a dispatch backed by it | **cut; the dispatch is blocked, nothing reaches the Twin** |
| `c1-main-jam-real-model` | **on by default**, `main` after #45, #49, #50 | real jam, real language model | **the model decided all 4 incidents in time; the Guardian approved all 5 commands; the Twin carried them out** |
| `c2-main-fake-reading-and-blocked-call` | on, `main` | forged WAT-01, then a dispatch backed by it | **cut; the dispatch is blocked, nothing reaches the Twin** |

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

## Run B: gate on, the Guardian's approval (pull request 45 at `399beb3`)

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

## Run C: `main` after pull requests 45, 49 and 50, the real language model

The merged `main`, the Guardian gate on by default (`config/overlays/real-guardian`), `qwen2.5-coder:7b` on a Colab
T4 (12 of 12 benchmark answers correct just before, median 3.8 s).

| Command | Decided by | Guardian | Twin | Effect |
|---|---|---|---|---|
| `trf-06-signal` priority | the model (4.5 s) | **approved** | `set_signal_plan` TRF-06 committed | 24.4 -> 27.4 km/h |
| `sh-05-signal` priority | the model (4.8 s) | **approved** | `set_signal_plan` SH-05 committed | 7.3 -> 10.4 km/h |
| `unit-police-01` dispatch centre | the model (same decision) | **approved** | `dispatch` EMG-05 committed | not measured |
| `unit-police-02` dispatch north-hills | the model (2.9 s) | **approved** | `dispatch` EMG-05 committed | not measured |
| `trf-05-signal` priority | the model (2.6 s) | **approved** | `set_signal_plan` TRF-05 committed | 35.4 -> 38.7 km/h |

Forged reading: `wl-wat-01` cut, no Brain command. The dispatch backed by it, sent to the Guardian as the Brain:
**blocked** (`trust_ref_not_trusted`, `trust_ref_expired`, `sensor_isolated`), no Twin action.

## What is still missing

- Grid calls stay blocked (`sensor_not_found`): the relay sends no power readings for the Guardian's `pm-` sensors.
