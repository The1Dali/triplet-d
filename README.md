# Triplet D

**One simulated city and three layers that have to agree on it: a Twin that is the city, a City Brain that decides what to do, and a Guardian that checks whether the data is telling the truth.**

A water sensor in the city reports 180.0. Nothing in the simulation produced that number. The Twin shows it. The Guardian has to say whether it can be believed. The Brain has to decide whether any valve moves because of it. This repository holds the three programs that answer those questions, and the logs that show which answers we can prove today.

Everything on this page carries one of four evidence tags, so you can tell a result from an intention at a glance (see [What has run](#what-has-run-and-where-the-proof-sits)).

---

## The three layers

| Layer | Team | Code owner | Folder | What it does | How it talks |
|---|---|---|---|---|---|
| **Twin** | Trinity | [@The1Dali](https://github.com/The1Dali) | [`twin/`](twin/) | The city itself: 38 nodes in 6 zones. Sensors send readings, actuators (traffic signals, valves) change the city, and every command passes a signed-token gate. A separate live dashboard shows the run. | MCP over HTTP (port 8000), MQTT out to the Brain, optional relay out to the Guardian |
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
    GB["Guardian bridge"]
    BUS[("MQTT broker, TLS, port 8883")]
    M["Brain modules"]
  end
  subgraph GUARD["Guardian (black box)"]
    G["REST and WebSocket, port 8100"]
  end
  B -->|"MCP: readings, commands"| T
  L -->|"MQTT, signed envelopes"| BUS
  B -->|"MQTT"| BUS
  G -->|"WS verdicts; REST status and containment"| GB
  GB -->|"MQTT verdicts, quarantine, status"| BUS
  BUS --- M
  R -->|"POST /v1/readings (tested 9 Dec)"| G
  M -.->|"POST /v1/actuator-calls (not in live run)"| G
  G -.->|"containment through relay (404)"| T
```

The Twin relay, real Guardian, and Brain's Guardian bridge ran together on 9 December. The fake-water verdict reached
the Brain, but a real traffic jam was falsely rejected and Guardian containment returned 404. The Brain team's
evidence is in [`brain/docs/test-runs/2026-12-09/`](brain/docs/test-runs/2026-12-09/). Dashed lines are not proven
working; the containment path was attempted and failed. See [INTEGRATION.md](INTEGRATION.md) for the remaining gaps.

---

## What stands out

**Every layer survives its neighbours failing.** Twin, Brain and Guardian each start alone, with stand-ins for the other two, and each has its own setup and tests. A partner that is late or down does not stop the other two from showing their work.

**The city is hurt on purpose, six ways, and each one leaves a log.** A real traffic jam, a fake reading, a stuck sensor, a replay of old data, a permission token used twice, a permission token with one altered character. The scripts that run them refuse to overwrite an earlier run and stop before touching the city if something looks wrong, so a log is the record of exactly one run.

**A forged command does not get through the gate.** In signed mode the Twin's gate checks signature and reuse on every actuator command. Two live runs show it refusing both a replayed token and a forged one.

**Every event points to its cause.** The shared log links each event to the one that triggered it, and anything produced by a stand-in says so with `stand_in: true`. You can follow one reading to its verdict, its decision and its command without guessing which layer wrote what.

**The Twin speaks both partners' languages.** It translates eight sensor kinds for the Brain's message bus over TLS, keeps a retained Last Will message so the Brain learns if the Twin dies, forwards each late reading once and recovers cleanly after a restart. Its relay toward the Guardian was built from the Guardian's own Interface Card and reproduces the worked HMAC example in it.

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

State of 9 December 2026, one row per interaction a jury would ask about:

| Interaction | Tag | Evidence and what is missing |
|---|---|---|
| Twin to Brain (readings out, commands back) | Logged by that team | The Brain team ran its bridge against the real Twin with its own Guardian stand-in. Logs in [`brain/docs/test-runs/2026-12-07/`](brain/docs/test-runs/2026-12-07/). The Twin ran with unsigned tokens, because the Brain's bridge sends an unsigned stand-in token. |
| Twin to Guardian (readings in, verdict out) | Logged by that team | Real Twin relay and real Guardian ran on 9 Dec. Fake WAT-01 was rejected; the jam was falsely judged spoofing. See [`brain/docs/test-runs/2026-12-09/`](brain/docs/test-runs/2026-12-09/). |
| Brain to Guardian (verdicts consumed) | Logged by that team | Brain's Guardian bridge connected by WebSocket, verified verdict signatures, and forwarded verdicts/quarantine/status to Brain. It did not exercise Brain actuator-call authorization. |
| Guardian to Twin (containment command) | Logged by that team; failed | The Guardian attempted containment, but the relay command side returned 404. |
| Three-layer reading/verdict path | Logged by that team; incomplete | Real Twin, relay, Guardian and Brain bridge ran with a mock LLM. Run 2 passed 11/15 checks; all four failures were the real jam. No functioning command/containment path was demonstrated. |

### What the Twin's own logs show

Six scenarios ran live against the Twin on 8 December 2026. A *tick* is one step of the simulated clock. Each log is a JSON Lines file (one event per line) in which an event names the event that caused it in `caused_by`, so you can follow a chain from a reading to what it triggered.

| Scenario | What was done to the city | What the log shows | Tag |
|---|---|---|---|
| Real traffic jam | A jam starts on a node the Twin picks (it picked `SH-05`) | The jam spreads over `SH-05`, `SH-06`, `TRF-02`, `TRF-06` and `TRF-08` from tick 4 to tick 64 | [Logged here](logs/real-jam-run-42-002.jsonl) |
| Fake reading | Water sensor `WAT-01` is forced to report 180.0 | The false value appears from tick 4 to tick 34 | [Logged here](logs/fake-reading-run-42-003.jsonl) |
| Stuck sensor | Water sensor `WAT-02` freezes at 45.4 | The value stays flat from tick 4 to tick 34 | [Logged here](logs/stuck-sensor-run-42-004.jsonl) |
| Replay | Water sensor `WAT-03` sends old data, 30 ticks late | Replayed values from tick 36 to tick 66 | [Logged here](logs/replay-exact-run-42-005.jsonl) |
| Permission token used twice | One signed token is sent twice, under two request keys | First use accepted at tick 3, second refused `TOKEN_REUSED` at tick 5 | [Logged here](logs/token-reused-run-42-002.jsonl) |
| Permission token tampered | One character of the token's signature is changed | Refused `TOKEN_INVALID` at tick 3, no action recorded | [Logged here](logs/token-tampered-run-42-003.jsonl) |

These six show how the Twin behaves when it is hurt. They say nothing yet about how the Brain or the Guardian respond, and we do not use them that way. The two token rows used the Twin team's own stand-in for the Guardian to mint the token. Every log is a plain text file: open it and read it.

## Follow one false reading through the city

The chain the three layers are meant to hold together, and how much of it has run:

| Step | What should happen | Where it stands |
|---|---|---|
| 1 | The Twin shows water sensor `WAT-01` at 180.0, a value no real sensor produced. | **Logged here**, Twin alone (fake reading above). |
| 2 | The reading reaches the Guardian, which returns a verdict. | **Logged here**, with the real Guardian: `wl-wat-01` came back `untrusted` with score 0.0 and was isolated (`logs/real-guardian-fake-reading-guardian-audit.jsonl`). The Guardian's order to the Twin failed with a 404, so the Twin was not told. |
| 3 | The Brain sees that the Guardian does not trust the reading and chooses no action. | **Logged by the Brain team** in the 9 Dec real run: the bridge quarantined `wat-01-water-level`; run 2 opened no incident and sent no valve command. |
| 4 | The Twin receives no actuator command and its state does not change. | **No command was sent** in the fake-water run. Guardian containment itself failed with 404, so the Twin was not told to isolate the sensor. |

The partner-run evidence and its full checks are in [`brain/docs/test-runs/2026-12-09/`](brain/docs/test-runs/2026-12-09/).

---

## The Twin's front door: permission tokens

Anything that changes the city (a traffic signal, a valve) goes through one tool, `actuate`. It refuses a command unless the command carries a permission token: a short signed slip that says "the Guardian allows this action". The Twin checks the signature, checks that the slip is the one it expects, and refuses a slip it has already seen.

- **Two modes.** `unsigned` accepts the Brain bridge's stand-in token, which is what makes today's Twin and Brain runs possible. `signed` accepts only tokens signed with the Guardian's private key. The Twin ships in `unsigned` mode.
- **What a signed Twin refuses**, shown live: a reused token (`TOKEN_REUSED`) and a tampered one (`TOKEN_INVALID`). See the last two rows of the table above.
- **A caution for the jury.** The token format is a design choice of the Twin layer. The challenge text does not define one. Which layer mints tokens in a joint run is not settled yet.
- **A caution for anyone running the three layers together.** Use the unsigned Twin. A signed Twin refuses the Brain bridge's stand-in tokens.

## Security, layer by layer

| Layer | What stops a lie or a forged command | Shown by |
|---|---|---|
| Twin | One secret key per caller (Brain, Guardian, scenario runner, relay). Signed permission tokens on every actuator command. HMAC-signed envelopes on what the relay sends to the Guardian. | Token logs above. Key and token rules in [`twin/INTERFACE.md`](twin/INTERFACE.md). |
| City Brain | Broker reachable over TLS only, one broker account per participant, an HMAC on every message. | [`brain/INTERFACE.md`](brain/INTERFACE.md), run logs of 7 December. |
| Guardian | Signed verdicts, an API key on its REST side, containment of suspicious sensors. | [`guardian/INTERFACE.md`](guardian/INTERFACE.md). |

---

---

## Start

**No single command starts the three layers yet.** Each layer has its own first-time setup: the Twin writes its keys with `python -m twin.make_env`, the Brain creates certificates, keys and broker accounts with `tools/setup.py`, and the Guardian reads its keys from a `.env` file. [`docker-compose.yml`](docker-compose.yml) is a placeholder until the three setups agree. Each layer starts alone, with stand-ins for the other two. The commands below come from each layer's own README.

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

**The two layers that have run together** (Twin with the Brain's bridge and the Brain's Guardian stand-in). Start the Twin first, in `twin/`, then:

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
| Twin | 8101 | health page of the optional relay |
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
├── docker-compose.yml    placeholder
├── .github/CODEOWNERS    one owner per team folder
├── scenarios/            trigger scripts, one per scenario
├── logs/                 one log per scenario run
├── twin/                 README.md, INTERFACE.md, src/, mocks/, tests/
├── brain/                same structure
└── guardian/             same structure
```

Each team commits only inside its own folder, and CODEOWNERS enforces it. The root files and `scenarios/` and `logs/` are shared.

## Gaps we state up front

1. No single command starts the city (see Start).
2. The real three-layer reading/verdict path ran, but the real jam failed four checks; rerun after Guardian model updates. The control/actuation path is still incomplete.
3. The relay forwards cameras, water level and flow only. It has been run against the real Guardian; power, air quality and calls do not reach Guardian.
4. The live run used relay IDs such as `wl-wat-01`, which the Brain bridge maps to Brain IDs such as `wat-01-water-level`. Guardian now maps planned Twin metadata IDs to the relay-style IDs; that exact path still needs a live rerun.
5. The Twin ships unsigned by default. The signed mode has run live twice, with a stand-in Guardian.
6. The permission token format is the Twin layer's own design, not part of the challenge text.

Each layer's own list of limits is in its Interface Card and in the report.

## Words used here

- **Twin**: the simulated city and everything that talks to it.
- **MCP**: a standard way for programs to call each other's tools over HTTP.
- **MQTT**: a message bus. Programs publish to a topic on a central broker and others subscribe to it.
- **HMAC**: a checksum made with a secret key, so a receiver can tell a message was not changed on the way.
- **Stand-in (mock)**: a small fake of another layer, used to run one layer alone. Its events carry `stand_in: true`.
- **Permission token**: the signed slip that lets an actuator command through the Twin's gate.
- **Tick**: one step of the Twin's simulated clock.
