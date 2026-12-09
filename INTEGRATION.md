# Integration

How the three layers connect. State of 9 December 2026, incorporating the Brain team's live-run report. Solid lines
are paths shown working with saved evidence; dashed lines are not yet proven to work. A dashed path may have been
attempted and failed.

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
  R -->|"POST /v1/readings (tested)"| G
  M -.->|"POST /v1/actuator-calls (not in live run)"| G
  G -.->|"containment through relay (404 in live run)"| T
```

The Twin and Brain previously ran with a stand-in Guardian. On 9 December, the Brain team also ran the real Twin and
relay against the real Guardian and its new Guardian bridge. The reading/verdict path ran, but the live jam checks
failed and Guardian containment could not reach the Twin; details are in
[`brain/docs/test-runs/2026-12-09/README.md`](brain/docs/test-runs/2026-12-09/README.md).

## Protocol

| From to | Transport | How it is authenticated | Defined in |
|---|---|---|---|
| Brain bridge to Twin | MCP (a tool-calling protocol) over HTTP, port 8000: `get_readings`, `emergency_calls`, `preview_action`, `actuate` | one key per caller (the Brain's is `TWIN_KEY_CITY_BRAIN`); `actuate` also needs a permission token | `brain/README.md`, `twin/README.md` |
| Twin's Brain link to Brain | MQTT (a publish and subscribe message bus), TLS | broker account and an HMAC (a keyed checksum) on every message | `brain/README.md`, `brain/INTERFACE.md` |
| Twin's relay to Guardian | `POST /v1/readings` | Signed envelopes; exercised with the real relay and Guardian on 9 Dec | `guardian/INTERFACE.md` sections 2 to 4; live-run report |
| Guardian to Brain | `WS /v1/ws/verdicts`, plus `/v1/containment` and `/health` | Bridge verifies verdict signatures; exercised on 9 Dec | Brain `guardian-bridge` and live-run report |
| Brain to Guardian | `POST /v1/actuator-calls` | API key | `guardian/INTERFACE.md` section 4.3; not part of the 9 Dec live scenario |
| Guardian to Twin | Containment through the relay's command side | The 9 Dec run got 404; the relay command endpoint is not built | Live-run report; `twin/config/relay.yaml` |

Who sends what to the Brain's message bus when both the Brain's bridge and the Twin's link run: agreed on 8 December,
the Twin's link sends readings and `twin/status`, the Brain's bridge sends the city description (`twin/meta`), commands
and their acknowledgements. The Brain's bridge also sends the emergency calls (its `publish_calls` setting, pull request 18); the Twin's link sends none. The setting names
are in `brain/README.md`, section "Who publishes what".

**Permission tokens.** Every actuator command to the Twin carries a permission token. The Twin accepts two modes
(`tokens.mode` in its config): unsigned, and signed with a key pair (a public-key signature) where only the
Guardian should hold the private key. The signed format is the Twin team's design (`twin/mocks/token_tool.py`) and is not in the
challenge text. The Brain's bridge sends an unsigned stand-in token, so it only works against an unsigned Twin.

## Open points between the layers

These are the remaining gaps after the 9 December live reading/verdict run.

| Point | What we know | Who settles it |
|---|---|---|
| Command route | Guardian containment reached the relay but failed with 404 because its command side is not built. The Twin's own `actuate` tool is MCP. | Guardian and Twin teams |
| Token issuer | No code that signs permission tokens was found in `guardian/src`: a search on 8 December for `ed25519`, `sign_token` and `mint` found nothing. Only the design PDF mentions it. The search covers those words only. | Guardian team |
| IDs | The live run used relay IDs such as `wl-wat-01`; the Brain bridge maps these to Brain IDs such as `wat-01-water-level`. Guardian now maps incoming Twin water/flow metadata IDs to those relay-style IDs. The exact metadata-ID path still needs a live rerun. | Twin and Guardian teams |
| City model | The 9 Dec run used the prior Guardian city config and falsely rejected a real jam. Guardian adjacency and real relay-zone types/ranges have now been updated locally; the Brain team still needs to rerun the live scenario. | Guardian team |
| Clock | A joint run needs the Twin started with `TWIN_CLOCK_START=now`. | whoever runs it |
| Start | The Guardian's README expects a root compose file that passes `GUARDIAN_URL`, `TWIN_URL` and `TWIN_HMAC_SECRET`. The Twin names its keys `TWIN_KEY_*`. | all three |

## One scenario end to end

**Status: the fake-water reading/verdict/Brain-decision path was run on 9 Dec.** The Guardian returned untrusted for
`wl-wat-01`, isolated it, and raised a spoofing alert. The Brain bridge quarantined `wat-01-water-level`; in the
second run the Brain opened no incident and sent no valve command. The Guardian's containment call to the Twin failed
with 404. Full results are in
[`brain/docs/test-runs/2026-12-09/README.md`](brain/docs/test-runs/2026-12-09/README.md).

A fake reading, caught by the Guardian, so that the Brain does nothing:

The 9 Dec live report used a real Twin fake-water scenario rather than the earlier `SH-05` stand-in scenario. The
reading reached the real Guardian through the relay, and the Brain bridge acted on its signed verdict. This proves
the read/verdict path, not the command path: no Twin command was sent, and Guardian containment returned 404.

The same real run also tested a genuine traffic jam. Guardian falsely classified it as spoofing because its city
model and neighbour map were stale. The relay-zone adjacency and model bounds have since been corrected in Guardian
configuration; a rerun is still needed to verify that the jam is corroborated.

## Words used here

- **MCP**: a standard way for programs to call each other's tools over HTTP. The Twin exposes its tools this way.
- **MQTT**: a message bus. Programs publish to a topic on a central broker and others subscribe to it.
- **HMAC**: a checksum made with a secret key, so a receiver can tell the message was not changed.
- **Stand-in (mock)**: a small fake of another layer, used to run one layer alone. Its events carry `stand_in: true`.
