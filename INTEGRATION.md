# Integration

How the three layers connect. State of 10 December 2026, from the three layers' READMEs and Interface Cards. A solid line below has been run together with a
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
  R -->|"POST /v1/readings"| G
  G -->|"verdicts, WebSocket"| M
  G -->|"POST /tools/action"| R
  R -->|"MCP: cut and release"| T
  M -.->|"actuator calls"| G
```

Solid lines have run between the real layers (see [TESTBOOK.md](TESTBOOK.md)). The dashed line has not.

## Protocol

| From to | Transport | How it is authenticated | Defined in |
|---|---|---|---|
| Brain bridge to Twin | MCP (a tool-calling protocol) over HTTP, port 8000: `get_readings`, `emergency_calls`, `preview_action`, `actuate` | one key per caller (the Brain's is `TWIN_KEY_CITY_BRAIN`); `actuate` also needs a permission token | `brain/README.md`, `twin/README.md` |
| Twin's Brain link to Brain | MQTT (a publish and subscribe message bus), TLS | broker account and an HMAC (a keyed checksum) on every message | `brain/README.md`, `brain/INTERFACE.md` |
| Twin's relay to Guardian | `POST /v1/readings` | signed envelope; the API key rule is in the Guardian's card | `guardian/INTERFACE.md` sections 2 to 4 |
| Guardian to Brain | `WS /v1/ws/verdicts`, `POST /v1/verdicts/request` | API key | `guardian/INTERFACE.md` section 5 |
| Brain to Guardian | `POST /v1/actuator-calls` | API key | `guardian/INTERFACE.md` section 4.3 |
| Guardian to Twin | `POST /tools/{action}` on the Twin's relay, port 8101 | header `X-API-Key` (`TWIN_TOOLS_API_KEY`) | `twin/INTERFACE.md` |

Who sends what to the Brain's message bus when both the Brain's bridge and the Twin's link run: agreed on 8 December,
the Twin's link sends readings and `twin/status`, the Brain's bridge sends the city description (`twin/meta`), commands
and their acknowledgements. The Brain's bridge also sends the emergency calls (its `publish_calls` setting, pull request 18); the Twin's link sends none. The setting names
are in `brain/README.md`, section "Who publishes what".

**Permission tokens.** Every actuator command to the Twin carries a permission token. The Twin accepts two modes
(`tokens.mode` in its config): unsigned, and signed with a key pair (a public-key signature) where only the
Guardian should hold the private key. The signed format is the Twin team's design (`twin/mocks/token_tool.py`) and is not in the
challenge text. The Brain's bridge sends an unsigned stand-in token, so it only works against an unsigned Twin.

## Open points between the layers

The three layers start together. These points are still open.

| Point | What we know | Who settles it |
|---|---|---|
| Real jam | The Guardian rejects it as faked data (row `compose-real-jam`). | Guardian team |
| Brain asks before acting | `POST /v1/actuator-calls` has not run between the real layers. | Brain and Guardian teams |
| Signed tokens | The Brain's bridge sends unsigned stand-in tokens, so the Twin runs unsigned. | all three |
| IDs | A water sensor is `WAT-01.water_level` in the Twin, `wl-wat-01` at the Guardian and `wat-01-water-level` in the Brain. The relay and the Brain's bridge translate. | all three |
| Run log | The Brain writes to `brain/run-logs`, which the Twin's merge step does not read. | Twin and Brain teams |

## One scenario end to end

A fake water level, with all three real layers (row `compose-fake-reading`, files `logs/compose-fake-reading-*`):

1. The Twin reports 180 cm on `WAT-01`.
2. The relay forwards it, and the Guardian judges `wl-wat-01` untrusted.
3. The Guardian orders the sensor cut. The relay passes the order on and the Twin applies it.
4. The Brain receives the verdict and marks the sensor quarantined. It sends no command and records no decision.

## Words used here

- **MCP**: a standard way for programs to call each other's tools over HTTP. The Twin exposes its tools this way.
- **MQTT**: a message bus. Programs publish to a topic on a central broker and others subscribe to it.
- **HMAC**: a checksum made with a secret key, so a receiver can tell the message was not changed.
- **Stand-in (mock)**: a small fake of another layer, used to run one layer alone. Its events carry `stand_in: true`.
