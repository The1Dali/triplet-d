"""The pure building blocks of the Twin's link to the Brain (no network code yet).

seal.py       the Brain's message envelopes: body text, HMAC-SHA256, sealing and opening.
translate.py  our readings and our city -> the Brain's message bodies and topics.
config.py     reads config/brainlink.yaml and the shared key files.

The Brain's interface card (R1), sections "Transport and authentication", "Inputs" and
"Pointing the Brain at another partner", is the reference for every name and body here.
"""
