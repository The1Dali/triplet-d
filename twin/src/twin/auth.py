"""Who is calling? One secret per caller, checked on every request.

The caller sends   Authorization: Bearer <secret>   and the Twin maps the secret to an identity.
A secret that matches nothing is treated as "not logged in".
"""
import hmac
from collections.abc import Mapping
from enum import StrEnum

from .settings import Secrets


class Identity(StrEnum):
    CITY_BRAIN = "city_brain"
    GUARDIAN = "guardian"
    SCENARIO = "scenario"       # whoever runs scenarios (scripts, the demo button). Not a layer.
    RELAY = "relay"             # optional (only exists when TWIN_KEY_RELAY is set): a bridge that acts for the Guardian's approved calls


class KeyRing:
    def __init__(self, keys: Mapping[Identity, str]):
        self._keys = {ident: key.encode() for ident, key in keys.items()}

    @classmethod
    def from_secrets(cls, secrets: Secrets) -> "KeyRing":
        keys = {
            Identity.CITY_BRAIN: secrets.city_brain.get_secret_value(),
            Identity.GUARDIAN: secrets.guardian.get_secret_value(),
            Identity.SCENARIO: secrets.scenario.get_secret_value(),
        }
        if secrets.relay is not None:            # no relay key, no relay caller: nobody can log in as one
            keys[Identity.RELAY] = secrets.relay.get_secret_value()
        return cls(keys)

    def identify(self, token: str | None) -> Identity | None:
        """Constant-time comparison against every key, so timing does not reveal which one was close."""
        if not token:
            return None
        candidate = token.encode()
        found: Identity | None = None
        for ident, key in self._keys.items():
            if hmac.compare_digest(candidate, key):
                found = ident
        return found


def token_from_headers(headers: Mapping[str, str]) -> str | None:
    value = headers.get("authorization", "")
    scheme, _, token = value.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


# Who may call what. Tools in HIDDEN_TOOLS do not even appear in the tool list for anyone else,
# and calling them without access gives the same "Unknown tool" error as a tool that does not exist.
LAYERS = frozenset({Identity.CITY_BRAIN, Identity.GUARDIAN})
# The relay is the smallest caller: it may read the clock, the readings and the action list, preview and actuate,
# and carry the Guardian's three containment orders through its command door.
# It gets no other containment tool, no city graph, no node list and no scenario tool, and it is not allowed on the live feed.
RELAY_ONLY = frozenset({Identity.RELAY})
ACTORS = frozenset({Identity.CITY_BRAIN, Identity.RELAY})      # who may preview and actuate (a token is still needed)
TOOL_ACCESS: dict[str, frozenset[Identity] | None] = {     # None = anyone, even without a key
    "get_capabilities": None,
    "list_nodes": LAYERS,
    "get_readings": LAYERS | RELAY_ONLY,
    "get_clock": LAYERS | RELAY_ONLY,
    "list_actions": LAYERS | RELAY_ONLY,
    "actuate": ACTORS,                                 # the permission table: the Brain requests, Guardian signs (the relay, when there is one, signs for the Guardian)
    "preview_action": ACTORS,                          # dry-run of actuate: same callers as actuate, changes nothing
    "get_city_graph": LAYERS,                          # nodes, links, distances, zones, roads (ours, agreed with CIVIS 23 Oct)
    "get_nearest_nodes": LAYERS,                       # closest nodes to one node, optional domain or role filter (ours)
    "get_containment_state": LAYERS,                   # which devices are cut off, caps used (ours, not in the spec)
    "isolate_sensor": frozenset({Identity.GUARDIAN, Identity.RELAY}),  # the permission table: Guardian contains, the relay carries his orders
    "quarantine_device": frozenset({Identity.GUARDIAN, Identity.RELAY}),
    "rollback_reading": frozenset({Identity.GUARDIAN}),
    "release_device": frozenset({Identity.GUARDIAN, Identity.RELAY}),  # ours, not in the spec
    "get_quarantine_lane": frozenset({Identity.GUARDIAN}),   # held data stays away from the Brain (ours)
    "run_scenario": frozenset({Identity.SCENARIO}),
}
HIDDEN_TOOLS = frozenset({"run_scenario"})
