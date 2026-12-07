"""Which zone each node sits in, without asking the Twin for it.

The relay may not call `list_nodes` (it is the smallest caller on purpose). The city is made from the seed in
config/twin.yaml, so the relay builds the same city itself and checks its fingerprint against the one the Twin reports
on /health (no key needed). A different seed or a different generator gives a different fingerprint, and the relay must
refuse to start, because every zone it would send would be a guess.
"""
from ..generator import fingerprint, generate
from ..settings import TwinConfig


def node_zones(cfg: TwinConfig) -> tuple[dict[str, str], str]:
    """(node id -> our zone name, city fingerprint) for the city this config describes."""
    topology, _layout = generate(cfg)
    return {n.node_id: n.zone for n in topology.nodes}, fingerprint(topology)
