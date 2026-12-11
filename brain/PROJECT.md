# City Brain: project start guide and briefing

The City Brain is one of the three layers of Triplet D (Twin, Guardian, City Brain). This file covers the
`brain/` folder: how to run it from scratch, and a short briefing that can be sent as it is.
Details per module: [README.md](README.md). Demo steps: [docs/demo-runbook.md](docs/demo-runbook.md).

---

## Part 1: How to start

Keep this part in sync with the Setup section of [README.md](README.md).

### Prerequisites

| Need | Version | Why |
|---|---|---|
| Python | 3.11 or newer (tested on 3.12) | every Brain module |
| Docker | any recent (tested on 29.x) | the MQTT broker (Mosquitto 2, TLS only) |
| Ollama | optional | the real local LLM; without it use `--mock-llm` |
| Node.js | optional | only to rebuild the timeline UI (`ui/`); the built page is served by `src.timeline` |

This laptop has no usable GPU. For the real LLM, run Ollama on the GPU laptop or on Colab, and point the
Brain at it (see "Real LLM" below).

### Install (once, from `brain/`)

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt     # Windows: .venv\Scripts\pip
python tools/setup.py                         # CA + broker certificate, HMAC keys, broker accounts in secrets/
```

`tools/setup.py` writes only into `brain/secrets/` (git-ignored, never committed). Share `secrets/ca.crt` with the
other teams; keys go privately, never in a commit, PR or chat.

### Environment variables and config (names only)

| Name | Used by | What it is |
|---|---|---|
| `BRAIN_CONFIG_DIR` | every module | another config folder instead of `config/` |
| `BRAIN_CONFIG_OVERLAY` | every module | an overlay on top of `config/`, e.g. `config/overlays/remote-llm`, `config/overlays/docker` |
| `TWIN_URL` | twin bridge | the real Twin's MCP address (default in `config/twin-bridge.yaml`) |
| `TWIN_KEY_CITY_BRAIN` | twin bridge | the Twin's key for the Brain (from `twin/.env`) |
| `TWIN_KEY_SCENARIO` | live checks only | the Twin's scenario key, to start Twin scenarios |
| `GUARDIAN_URL` | guardian bridge | the real Guardian's address |
| `GUARDIAN_BRAIN_API_KEY` | guardian bridge | the Guardian's `BRAIN_API_KEY` (or file `secrets/guardian-brain-api-key.txt`) |
| `GUARDIAN_VERDICT_KEY` | guardian bridge | the Guardian's `GUARDIAN_HMAC_KEY`, to check its verdicts (or `secrets/keys/guardian-verdict.key`) |
| `TWIN_BRIDGE_GUARDIAN_GATE` | twin bridge | `true`: ask the Guardian (`POST /v1/actuator-calls`) before each command; default off. In the root compose: `BRAIN_GUARDIAN_GATE=true` |

Config files: `config/*.yaml`, one per module (broker, security, input, detection, llm, scoring, output,
timeline, graph, twin-bridge, guardian-bridge).

### Run

Brain alone, with mocks of the Twin, the Guardian and the LLM (no GPU, no partner needed):

```bash
docker compose up -d broker                   # from brain/; skip if a broker already listens on 8883
python run.py --mocks --mock-llm              # every Brain module + mock Twin + mock Guardian + mock LLM
```

Then, from the repository root:

```bash
python scenarios/run.py B2                    # one scenario, one log in logs/
python scenarios/run.py --all                 # the 15 scenarios (B1-B14, T5), about 15 minutes
python scenarios/make_testbook.py             # refresh the City Brain section of TESTBOOK.md
```

With the real Twin and the real Guardian (all on this machine, mock LLM), from `brain/`:

```bash
python tools/demo_stack.py                    # Twin, Guardian, relay, Brain, in order; Ctrl+C stops them
python tools/demo_stack.py --llm remote       # same, with the real LLM on another machine (Colab over Tailscale)
```

All three layers in Docker (root compose), from the repository root, first time only:

```bash
mkdir -p logs twin/run-logs brain/run-logs brain/logs/compose guardian/logs guardian/data
(cd brain && python tools/setup.py)
(cd twin && python -m twin.make_env --relay)  # or --relay-only if twin/.env already exists
(cd twin && python -m twin.compose_env)       # writes twin/compose.env (git-ignored, holds keys)
docker compose --env-file twin/compose.env up --build
# with the Guardian gate (every command asks the Guardian first; blocked until the Guardian accepts the Brain's names):
BRAIN_GUARDIAN_GATE=true docker compose --env-file twin/compose.env up --build
```

Real LLM: Ollama with `qwen2.5-coder:7b` (fallback `qwen2.5:3b`) on `127.0.0.1:11434`. If it runs on another
machine, forward it to that address and add `BRAIN_CONFIG_OVERLAY=config/overlays/remote-llm`.

### Test

```bash
.venv/bin/python -m pytest -q                 # from brain/: 809 passed, 1 skipped (11 Dec 2026)
python scenarios/run.py --check               # from the repo root: the 15 scenario files are valid
```

### Ports and URLs

| Port | What |
|---|---|
| 8883 | MQTT broker, TLS only |
| 8090 | live timeline: http://127.0.0.1:8090 |
| 8095 | graph context API |
| 8000 | real Twin (MCP), when running |
| 8100 | real Guardian, when running |
| 8101 | Twin team's relay, when running |
| 11434 | Ollama (real LLM) |

### Common problems

| Symptom | Cause | Fix |
|---|---|---|
| Broker logs `Unable to open pwfile` | the container user cannot read the 0600 files | `chmod 644 secrets/broker/passwd secrets/broker/server.key` |
| Port 8883 already in use | a host Mosquitto is running | use it, or stop it; for the root compose, do not publish the broker port |
| Every Guardian verdict refused | wrong `GUARDIAN_VERDICT_KEY` | use the Guardian's `GUARDIAN_HMAC_KEY` |
| LLM shown offline | Ollama not reachable on 127.0.0.1:11434, or a different model build | start or forward Ollama, or run with `--mock-llm` |
| Twin's `twin_fake_reading.py` fails with `--key: expected one argument` | the scenario key starts with `-` | reported to the Twin team; start the scenario through the Brain's own Twin client |
| A scenario prints `[SKIP] needs the mock LLM` | the real LLM is running | restart with `python run.py --mocks --mock-llm` |

---

## Part 2: Briefing

**One-line pitch.** A City Brain that turns trusted sensor data and resident calls into safe, signed actions for
a digital-twin city.

**Problem.** City sensor data can be faulty or forged, and an AI must not act on it blindly. A wrong command
opens the wrong valve or sends the only ambulance to a fake fire.

**Solution.** The Brain checks every message (signature, freshness, replay, format, range), detects incidents
from readings and emergency calls, lets a local LLM and a rule engine both propose responses, scores them, and
applies safety rules before it sends HMAC-signed commands. A separate Guardian layer judges the sensors; the
Brain uses its verdicts and quarantines. Every step is shown on a live timeline.

**Who it is for.** A city control room that wants automated responses it can trust and audit.

**My role.** City Brain team lead. Built and integrated the Brain layer (input checks, detection, LLM and rule
proposals, scoring, safety rules, signed output, timeline), its mocks of the other layers, the scenario runner
and Test Book generator, and the bridges to the real Twin and the real Guardian.

**Tech stack.** Python, MQTT (Mosquitto, TLS, per-layer ACL), HMAC-SHA256 envelopes, pydantic, MCP client (real
Twin), WebSockets (real Guardian), Ollama (Qwen 2.5), C99 math core, React timeline, Docker.

**Key features and results.**
- 15 one-command scenarios with mocks (floods, fire and ambulance, fake calls, prompt injection, LLM offline,
  Twin offline, quarantined valve): 15/15 PASS, 102/102 checks (10 Dec 2026), each with its log.
- 786 automated tests passing.
- With all three real layers in Docker: a forged water reading is caught, the sensor is cut and the Brain takes
  no action.
- Found and fixed a replay-check bug seen only with the real Twin: after a Twin reset, 2511 normal readings were
  refused; after the fix, 0.
- With the real Twin, the real Guardian and Qwen on a Colab GPU, a slow traffic jam was handled end to end, 9/9
  checks, the LLM deciding in 3.5 s.

**Context.** TSYP14 technical challenge (IEEE), Phase 2, Triplet D: three teams (Twin, Guardian, City Brain), each
owning one layer of the same repository. December 2026.

**Links.** Repository: https://github.com/The1Dali/triplet-d (folder `brain/`). Test Book: `TESTBOOK.md` at the
repository root.

**Resume bullets.**
- Built a smart-city decision layer that turns sensor readings and emergency calls into signed actuator
  commands, passing 15/15 end-to-end scenarios and 786 automated tests.
- Designed a zero-trust MQTT protocol (TLS, per-layer ACL, HMAC envelopes, replay and freshness checks) shared by
  three independent teams, and integrated it with their real Twin and Guardian layers.
- Combined a local LLM with a rule fallback and safety rules, so a slow, offline or prompt-injected model never
  causes an unsafe action.
