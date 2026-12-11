# Triplet D

**One simulated city and three layers that have to agree on it: a Twin that is the city, a City Brain that decides what to do, and a Guardian that checks whether the data is telling the truth.**

A water sensor in the city reports 180.0. Nothing in the simulation produced that number. The Twin shows it. The Guardian has to say whether it can be believed. The Brain has to decide whether any valve moves because of it. This repository holds the three programs that answer those questions, and the logs that show the answers.

Everything on this page carries one of four evidence tags, so you can tell a result from an intention at a glance (see [What has run](#what-has-run-and-where-the-proof-sits)).

---

## The three layers

| Layer | Team | Code owner | Folder | What it does | How it talks |
|---|---|---|---|---|---|
| **Twin** | Trinity | [@The1Dali](https://github.com/The1Dali) | [`twin/`](twin/) | The city itself: 38 nodes in 6 zones. Sensors send readings, actuators (traffic signals, valves) take commands, and every actuator command passes a token gate (signed mode is optional). A separate live dashboard shows the run. | MCP over HTTP (port 8000), MQTT out to the Brain, optional relay out to the Guardian |
| **City Brain** | The Architects | [@housseinelyatim-exe](https://github.com/housseinelyatim-exe) | [`brain/`](brain/) | Turns readings into incidents and decisions, then sends commands back to the city. | MQTT over TLS (port 8883), MCP client toward the Twin |
| **Guardian** | black box | [@Adam-BH](https://github.com/Adam-BH) | [`guardian/`](guardian/) | Answers "is this data telling the truth?" with a signed verdict, checks the Brain's actuator calls, and contains suspicious sensors. | REST and WebSocket (port 8100) |

Stack, in short: the Twin is Python 3.12 with FastAPI and uvicorn, pydantic and pytest. The Brain needs Python 3.11 or newer and Docker for its broker. The Guardian is Python with its own `make` targets.

## The city on one page

```mermaid
flowchart LR
  subgraph TWIN["Twin (Trinity)"]
    T["MCP tools, port 8000"]
    L["Brain link"]
    R["Relay (optional)"]
  end
  subgraph BRAIN["City Brain (The Architects)"]
    B["Twin bridge"]
    BUS[("MQTT broker, TLS, port 8883")]
    M["Brain modules"]
  end
  subgraph GUARD["Guardian (black box)"]
    G["REST and WebSocket, port 8100"]
  end
  B -->|"MCP: readings, commands"| T
  L -->|"MQTT, signed envelopes"| BUS
  B -->|"MQTT"| BUS
  BUS --- M
  R -->|"POST /v1/readings"| G
  G -->|"verdicts, WebSocket"| M
  G -->|"POST /tools/action"| R
  R -->|"MCP: cut and release"| T
  B -->|"actuator calls: approve, then act"| G
```

Every line has run between the real layers, with a saved log, the Brain asking the Guardian before it acts included: see [What has run](#what-has-run-and-where-the-proof-sits). Details are in [INTEGRATION.md](INTEGRATION.md).

---

## What stands out

**Every layer survives its neighbours failing.** Twin, Brain and Guardian each start alone, with stand-ins for the other two, and each has its own setup and tests. A partner that is late or down does not stop the other two from showing their work.

**The city is hurt on purpose, six ways, and each one leaves a log.** A real traffic jam, a fake reading, a stuck sensor, a replay of old data, a permission token used twice, a permission token with one altered character. The scripts that run them refuse to overwrite an earlier run and stop before touching the city if something looks wrong, so a log is the record of exactly one run.

**A forged command does not get through the gate.** In signed mode the Twin's gate checks signature and reuse on every actuator command. Two live runs show it refusing both a replayed token and a forged one.

**Every event points to its cause.** The shared log links each event to the one that triggered it, and anything produced by a stand-in says so with `stand_in: true`. You can follow one reading to its verdict, its decision and its command without guessing which layer wrote what.

**The Twin speaks both partners' languages.** It translates eight sensor kinds for the Brain's message bus over TLS, keeps a retained Last Will message so the Brain learns if the Twin dies, forwards each late reading once and recovers cleanly after a restart. Its relay toward the Guardian was built from the Guardian's own Interface Card and reproduces the worked HMAC example in it.

**The Brain asks before it acts.** Before every command the Brain's Twin bridge calls the Guardian (`POST /v1/actuator-calls`) with a fresh verdict on the sensor that checks the target. Only an approved command reaches the Twin; a blocked one, or a Guardian that does not answer, stops it. This is on by default whenever the real Guardian runs.

**The Brain brings its own tooling.** A live timeline on port 8090, a graph context API on port 8095, a language model that can be swapped for a mock when there is no GPU, and a check runner that plays calm, fake, stuck, replay and jam cases against the real Twin.

**The Guardian is a full service, not a script.** REST and WebSocket on port 8100, signed verdicts, a check on the Brain's actuator calls, containment of suspicious sensors, a timeline page of its own and a demo target in its Makefile.

**The teams review each other's code.** The Brain team went through the Twin's pull requests, found real bugs in the Brain link and the dashboard, and the fixes were merged on 8 December 2026.

**A live dashboard shows the city.** Sensors, actuators and incidents appear on port 8080 while a scenario runs, so a jury sees the event happen and the log afterwards.

---

## What has run, and where the proof sits

Four tags, used everywhere in this repository:

| Tag | Meaning |
|---|---|
| **Logged here** | A log file in [`logs/`](logs/), with its row in [TESTBOOK.md](TESTBOOK.md). |
| **Logged by that team** | A log in the folder of the team that ran it. We cite the path and do not restate the result as our own. |
| **Stand-in only** | It ran against a small fake (a stand-in) of the other layer. Every event a stand-in produces carries `stand_in: true`. |
| **On paper** | The interface is written down. Nobody has run it. |

One row per interaction. Row names refer to [TESTBOOK.md](TESTBOOK.md); the Brain team's runs are in [`brain/docs/test-runs/`](brain/docs/test-runs/).

| Interaction | Tag | What it shows |
|---|---|---|
| Twin to Brain | Logged by that team | The Brain's bridge reads and commands the real Twin ([`brain/docs/test-runs/`](brain/docs/test-runs/)). The Twin runs with unsigned tokens for this. |
| Twin to Guardian, and orders back | Logged here | Readings go in and cut orders come back through the Twin's relay (row `compose-guardian-containment`). |
| Guardian to Brain | Logged here | The Brain receives the real Guardian's verdicts and quarantines what it rejects (row `compose-fake-reading`). |
| Brain to Guardian | Logged by that team | Before each command the Brain asks the real Guardian. All five commands of the real jam were approved and carried out; a command backed by the forged sensor was blocked ([`guardian-gate-three-layers/`](brain/docs/test-runs/2026-12-11/guardian-gate-three-layers/)). |
| All three real, fake water level | Logged here | The Guardian rejects the value, the sensor is cut, the Brain sends no command (row `compose-fake-reading`). |
| All three real, real traffic jam | Logged by that team | The Brain, with the real language model (`qwen2.5-coder:7b`), decides the jam's four incidents in 2.6 to 4.8 s; the Guardian approves its three signal priorities and two police units, and the Twin carries them out (run C1 in [`guardian-gate-three-layers/`](brain/docs/test-runs/2026-12-11/guardian-gate-three-layers/)). |

The real jam with the Guardian's approval, command by command:

| Command | Guardian | Twin | Effect |
|---|---|---|---|
| `trf-06-signal` priority | approved | carried out | 24.4 → 27.4 km/h |
| `sh-05-signal` priority | approved | carried out | 7.3 → 10.4 km/h |
| `unit-police-01` to centre | approved | carried out | |
| `unit-police-02` to north-hills | approved | carried out | |
| `trf-05-signal` priority | approved | carried out | 35.4 → 38.7 km/h |

### What the Twin's own logs show

Six scenarios ran live against the Twin. A *tick* is one step of the simulated clock. Each log is a JSON Lines file (one event per line) in which an event names the event that caused it in `caused_by`, so you can follow a chain from a reading to what it triggered.

| Scenario | What was done to the city | What the log shows | Tag |
|---|---|---|---|
| Real traffic jam | A jam starts on a node the Twin picks (it picked `SH-05`) | The jam spreads over `SH-05`, `SH-06`, `TRF-02`, `TRF-06` and `TRF-08` from tick 4 to tick 64 | [Logged here](logs/real-jam-run-42-002.jsonl) |
| Fake reading | Water sensor `WAT-01` is forced to report 180.0 | The false value appears from tick 4 to tick 34 | [Logged here](logs/fake-reading-run-42-003.jsonl) |
| Stuck sensor | Water sensor `WAT-02` freezes at 45.4 | The value stays flat from tick 4 to tick 34 | [Logged here](logs/stuck-sensor-run-42-004.jsonl) |
| Replay | Water sensor `WAT-03` sends old data, 30 ticks late | Replayed values from tick 36 to tick 66 | [Logged here](logs/replay-exact-run-42-005.jsonl) |
| Permission token used twice | One signed token is sent twice, under two request keys | First use accepted at tick 3, second refused `TOKEN_REUSED` at tick 5 | [Logged here](logs/token-reused-run-42-002.jsonl) |
| Permission token tampered | One character of the token's signature is changed | Refused `TOKEN_INVALID` at tick 3, no action recorded | [Logged here](logs/token-tampered-run-42-003.jsonl) |

These six show how the Twin behaves when it is hurt. How the Brain and the Guardian respond is in the table above. The two token rows used the Twin team's own stand-in for the Guardian to mint the token. Every log is a plain text file: open it and read it.

## Follow one false reading through the city

The chain the three layers hold together, with all three real (row `compose-fake-reading`):

| Step | What happens | Where it stands |
|---|---|---|
| 1 | The Twin shows water sensor `WAT-01` at 180.0, a value no real sensor produced. | **Logged here** (`compose-fake-reading`). |
| 2 | The reading reaches the real Guardian, which returns a verdict. | **Logged here**: untrusted, and `WAT-01` is cut through the relay. |
| 3 | The Brain sees that the Guardian does not trust the reading and chooses no action. | **Logged here**: it received the verdict and marked the sensor quarantined. |
| 4 | The Twin receives no actuator command and its state does not change. | **Logged here**: no actuator command. The only change is the cut sensor. |
| 5 | A command backed by that reading is asked of the Guardian anyway, as the Brain. | **Logged by that team**: blocked (`trust_ref_not_trusted`, `sensor_isolated`), nothing reaches the Twin (run C2 in [`guardian-gate-three-layers/`](brain/docs/test-runs/2026-12-11/guardian-gate-three-layers/)). |

---

## The Twin's front door: permission tokens

Anything that changes the city (a traffic signal, a valve) goes through one tool, `actuate`. It refuses a command unless the command carries a permission token: a short signed slip that says "the Guardian allows this action". The Twin checks the signature, checks that the slip is the one it expects, and refuses a slip it has already seen.

- **Two modes.** `unsigned` accepts the Brain bridge's stand-in token, which is what the three-layer runs use. `signed` accepts only tokens signed with the Guardian's private key. The Twin ships in `unsigned` mode.
- **What a signed Twin refuses**, shown live: a reused token (`TOKEN_REUSED`) and a tampered one (`TOKEN_INVALID`). See the last two rows of the table above.
- **A caution for the jury.** The token format is a design choice of the Twin layer. The challenge text does not define one. In joint runs the Guardian's approval comes from its actuator-call check (above), and the Twin runs unsigned.
- **A caution for anyone running the three layers together.** Use the unsigned Twin. A signed Twin refuses the Brain bridge's stand-in tokens.

## Security, layer by layer

| Layer | What stops a lie or a forged command | Shown by |
|---|---|---|
| Twin | One secret key per caller (Brain, Guardian, scenario runner, relay). A permission token on every actuator command, signature checked in signed mode. HMAC-signed envelopes on what the relay sends to the Guardian. | Token logs above. Key and token rules in [`twin/INTERFACE.md`](twin/INTERFACE.md). |
| City Brain | Broker reachable over TLS only, one broker account per participant, an HMAC on every message. Every command approved by the Guardian before it reaches the Twin. | [`brain/INTERFACE.md`](brain/INTERFACE.md), [`guardian-gate-three-layers/`](brain/docs/test-runs/2026-12-11/guardian-gate-three-layers/). |
| Guardian | Signed verdicts, an API key on its REST side, a check on every actuator call, containment of suspicious sensors. | [`guardian/INTERFACE.md`](guardian/INTERFACE.md). |

---

## Start

**All three layers:** [`docker-compose.yml`](docker-compose.yml) starts the broker, Twin, Guardian, relay and Brain, with the Guardian's approval before each command switched on. It needs a first-time setup, listed at the top of that file, and has been run on Linux only. Then, from the repo root:

```bash
docker compose --env-file twin/compose.env up --build
```

The Brain starts with its mock language model; with Ollama reachable on the host, remove `--mock-llm` from the Brain's command in that file (see [`brain/PROJECT.md`](brain/PROJECT.md)).

**One layer alone**, with stand-ins for the others. The commands below come from each layer's own README.

**Twin** (Python 3.12, its own terminal):

```bash
cd twin
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
pip install -e . --no-deps
python -m twin.make_env      # writes .env with new random keys
python -m twin               # health check: http://127.0.0.1:8000/health
python -m pytest -q          # the Twin's tests
python -m twin.dashboard     # live dashboard on port 8080, a separate program
```

**City Brain** (Python 3.11+ and Docker, its own terminal):

```bash
cd brain
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python tools/setup.py
docker compose up -d broker
python run.py --mocks        # add --mock-llm without a GPU or Ollama
# live timeline: http://127.0.0.1:8090
```

**Guardian** (its own terminal):

```bash
cd guardian
make install && make test && make demo
```

**Twin and Brain only** (the Brain's Guardian stand-in). Start the Twin first, in `twin/`, then:

```bash
cd brain
docker compose up -d broker
export TWIN_KEY_CITY_BRAIN=$(grep '^TWIN_KEY_CITY_BRAIN=' ../twin/.env | cut -d= -f2-)
python run.py --real-twin --mocks guardian --mock-llm
```

Never print a key. The Twin must run unsigned for this combination (see the token section).

## Ports

| Layer | Port | What |
|---|---|---|
| Twin | 8000 | MCP tools over HTTP |
| Twin | 8080 | dashboard, started separately |
| Twin | 8101 | the relay: health page and command door |
| Brain | 8883 | MQTT broker, TLS only |
| Brain | 8090 | live timeline |
| Brain | 8095 | graph context API |
| Guardian | 8100 | REST, WebSocket, timeline page |
| Guardian's stand-ins | 8101, 8102 | Twin stand-in, Brain stand-in |

Port 8101 appears twice (the Twin's relay and the Guardian's Twin stand-in). The two collide only when both run on one machine.

---

## Where to look

| You want to know | Open |
|---|---|
| How the layers connect, protocol by protocol | [INTEGRATION.md](INTEGRATION.md) |
| Every scenario, its expected output and its log file | [TESTBOOK.md](TESTBOOK.md) |
| What a layer sends and receives, with an example of each | `twin/INTERFACE.md`, `brain/INTERFACE.md`, `guardian/INTERFACE.md` |
| How to run one layer alone | `twin/README.md`, `brain/README.md`, `guardian/README.md` |
| The scripts that trigger each scenario | [`scenarios/`](scenarios/) (the Twin's use the prefix `twin_`; the Brain's runner is `run.py`) |
| Who owns which folder | [`.github/CODEOWNERS`](.github/CODEOWNERS) |

```
.
├── README.md             this page
├── INTEGRATION.md        diagram, protocols, open points, one scenario end to end
├── TESTBOOK.md           scenarios, expected outputs, log names
├── docker-compose.yml    starts the three layers
├── .github/CODEOWNERS    one owner per team folder
├── scenarios/            trigger scripts, one per scenario
├── logs/                 one log per scenario run
├── twin/                 README.md, INTERFACE.md, src/, mocks/, tests/
├── brain/                same structure
└── guardian/             same structure
```

Each team commits only inside its own folder, and CODEOWNERS enforces it. The root files and `scenarios/` and `logs/` are shared.

## Gaps we state up front

1. Power grid commands are not approved yet: the relay sends the Guardian no power readings to check them against.
2. The Twin ships unsigned by default, and the Brain needs it that way. The token format is the Twin layer's own design, not part of the challenge text.
3. The relay forwards cameras, water level and flow only.
4. Starting the city takes several setup steps, on Linux.

Each layer's own list of limits is in its Interface Card and in the report.

## Words used here

- **Twin**: the simulated city and everything that talks to it.
- **MCP**: a standard way for programs to call each other's tools over HTTP.
- **MQTT**: a message bus. Programs publish to a topic on a central broker and others subscribe to it.
- **HMAC**: a checksum made with a secret key, so a receiver can tell a message was not changed on the way.
- **Stand-in (mock)**: a small fake of another layer, used to run one layer alone. Its events carry `stand_in: true`.
- **Permission token**: the signed slip that lets an actuator command through the Twin's gate.
- **Tick**: one step of the Twin's simulated clock.
