"""The relay: a small bridge between the Twin and the Guardian (built from the Guardian's Interface Card 1.0).

envelope.py     turns the Twin's readings into the Guardian's signed reading envelopes (units, fields, zones, sequence numbers, intervals).
config.py       reads config/relay.yaml.
city.py         which zone each node sits in (built from the same seed as the Twin, fingerprint-checked).
secrets.py      the three secrets the relay holds: TWIN_KEY_RELAY, TWIN_HMAC_KEY, TWIN_API_KEY.
twin_reader.py  the relay's MCP connection to the Twin (relay key).
sender.py       the loop: read the Twin, convert, push to the Guardian's /v1/readings, count what came back.
app.py          the relay's web app (/health). `python -m twin.relay` starts it.
"""
