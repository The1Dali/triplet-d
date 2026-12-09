# Integration

How the three layers connect. State of 8 December 2026, from the three layers' READMEs and Interface Cards. A solid line below has been run together with a
saved log. A dashed line is an interface that is defined on paper and has not been run end to end.

## Diagram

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
  R -.->|"POST /v1/readings"| G
  M -.->|"verdicts, actuator calls"| G
  G -.->|"POST /tools/action, or MCP"| T
```

The Twin and the Brain run together over the solid lines (the Brain team's runs, with the Brain's own stand-in for the
Guardian). The three dashed lines have never run against another team's real code.

## Protocol

| From to | Transport | How it is authenticated | Defined in |
|---|---|---|---|
| Brain bridge to Twin | MCP (a tool-calling protocol) over HTTP, port 8000: `get_readings`, `emergency_calls`, `preview_action`, `actuate` | one key per caller (the Brain's is `TWIN_KEY_CITY_BRAIN`); `actuate` also needs a permission token | `brain/README.md`, `twin/README.md` |
| Twin's Brain link to Brain | MQTT (a publish and subscribe message bus), TLS | broker account and an HMAC (a keyed checksum) on every message | `brain/README.md`, `brain/INTERFACE.md` |
| Twin's relay to Guardian | `POST /v1/readings` | signed envelope; the API key rule is in the Guardian's card | `guardian/INTERFACE.md` sections 2 to 4 |
| Guardian to Brain | `WS /v1/ws/verdicts`, `POST /v1/verdicts/request` | API key | `guardian/INTERFACE.md` section 5 |
| Brain to Guardian | `POST /v1/actuator-calls` | API key | `guardian/INTERFACE.md` section 4.3 |
| Guardian to Twin | `POST /tools/{action}`, or MCP tool `{action}`, or MQTT `city/tools/{action}` | the Twin's key for the Guardian | `guardian/INTERFACE.md` section 1 |

Who sends what to the Brain's message bus when both the Brain's bridge and the Twin's link run: agreed on 8 December,
the Twin's link sends readings and `twin/status`, the Brain's bridge sends the city description (`twin/meta`), commands
and their acknowledgements. The Brain's bridge also sends the emergency calls (its `publish_calls` setting, pull request 18); the Twin's link sends none. The setting names
are in `brain/README.md`, section "Who publishes what".

**Permission tokens.** Every actuator command to the Twin carries a permission token. The Twin accepts two modes
(`tokens.mode` in its config): unsigned, and signed with a key pair (a public-key signature) where only the
Guardian should hold the private key. The signed format is the Twin team's design (`twin/mocks/token_tool.py`) and is not in the
challenge text. The Brain's bridge sends an unsigned stand-in token, so it only works against an unsigned Twin.

## Open points between the layers

These are the facts that block a run with all three real layers. The first three come from the Guardian team's
integration report of 8 December, the rest from reading the three layers' files.

| Point | What we know | Who settles it |
|---|---|---|
| Command route | The Guardian's client calls `POST /tools/{action}` on the Twin. The Twin's relay has no such route (`twin/config/relay.yaml` lists it as later), and the Twin's own tools are MCP (`actuate`). | Guardian and Twin teams |
| Token issuer | No code that signs permission tokens was found in `guardian/src`: a search on 8 December for `ed25519`, `sign_token` and `mint` found nothing. Only the design PDF mentions it. The search covers those words only. | Guardian team |
| IDs and zones | A water sensor is `WAT-01.water_level` in the Twin, `wl-wat-01` in the relay's pattern and `wat-01-water-level` in the Brain. The Guardian's policies still hold earlier IDs. The zone names in `twin/config/relay.yaml` are provisional. | all three |
| Brain to Guardian transport | The Brain's Guardian stand-in speaks MQTT (`brain/config/guardian-mock.yaml`). The Guardian's Interface Card speaks REST and WebSocket. A search of `brain/src`, `brain/config` and `brain/run.py` on 8 December found no use of the Guardian's REST or WebSocket paths (`/v1/verdicts`, `/v1/actuator-calls`, `ws/verdicts`). | Brain and Guardian teams |
| Clock | A joint run needs the Twin started with `TWIN_CLOCK_START=now`. | whoever runs it |
| Start | The Guardian's README expects a root compose file that passes `GUARDIAN_URL`, `TWIN_URL` and `TWIN_HMAC_SECRET`. The Twin names its keys `TWIN_KEY_*`. | all three |

## One scenario end to end

**Status: the chain below is the design. No run with a saved log exists yet.**

A fake reading, caught by the Guardian, so that the Brain does nothing:

1. The Twin shows a congestion index of 95.0 on `SH-05`, a value no sensor really produced. The Twin's index runs from 0 to 100.
2. The relay forwards it to the Guardian as a congestion score of 0.95 (the Guardian's contract allows 0 to 1). The Guardian returns a verdict with one of its four statuses (trusted, suspect, untrusted, unknown) and a trust score from 0 to 1. Which status it gives depends on which checks fire. This congestion value has not been run against the real Guardian; a fake water level has (`logs/real-guardian-fake-reading-guardian-audit.jsonl`: untrusted, score 0.0).
3. The Brain sees that the Guardian does not trust the reading, chooses no action, says why and raises an escalation.
The logged run (`logs/mock-fake-reading-refused-run-42-003.jsonl`) uses the Twin team's stand-in Guardian, which answers with the word "refuse" and a score of 0.15. The three layers have not run together against the real Guardian.
4. The Twin receives no actuator command, and its state does not change.

On 8 December 2026 a first pass with stand-ins produced the reading, a verdict with a canned score of 0.15, a Brain decision with no chosen action and an escalation, joined by `caused_by` links, every Guardian and Brain event marked `stand_in: true`. The files were not kept, so this is not evidence. This section gets its log name once the run is repeated and saved in `logs/`.

With the real layers, the same chain would use the interfaces above: the relay's `POST /v1/readings`, the Guardian's
verdict over `WS /v1/ws/verdicts`, and, for an approved action, `POST /v1/actuator-calls` and then a signed permission
token on the Twin's `actuate` tool. The dashed lines in the diagram are the parts nobody has run.

## Words used here

- **MCP**: a standard way for programs to call each other's tools over HTTP. The Twin exposes its tools this way.
- **MQTT**: a message bus. Programs publish to a topic on a central broker and others subscribe to it.
- **HMAC**: a checksum made with a secret key, so a receiver can tell the message was not changed.
- **Stand-in (mock)**: a small fake of another layer, used to run one layer alone. Its events carry `stand_in: true`.
