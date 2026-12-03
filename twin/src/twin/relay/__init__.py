"""The relay: a small bridge between the Twin and the Guardian (built from the Guardian's Interface Card 1.0).

envelope.py  turns the Twin's readings into the Guardian's signed reading envelopes (units, fields, zones, sequence numbers).
config.py    reads config/relay.yaml.
city.py      which zone each node sits in (built from the same seed as the Twin, fingerprint-checked).
"""
