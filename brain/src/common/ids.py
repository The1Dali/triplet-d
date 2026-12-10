"""Message ids prefixed by module: in-000501, det-000031, ..."""

from __future__ import annotations

import itertools
import re
import threading


class IdGenerator:
    def __init__(self, prefix: str, width: int = 6):
        self._prefix = prefix
        self._width = width
        self._counter = itertools.count(1)
        self._lock = threading.Lock()

    def next(self) -> str:
        with self._lock:
            n = next(self._counter)
        return f"{self._prefix}-{n:0{self._width}d}"


NODE_PATTERN = r"^([a-z]+-\d+)-"


def node_of(sensor_id: str, pattern: str = NODE_PATTERN) -> str:
    """The Twin node a Brain sensor id belongs to (`trf-01-avg-speed` -> `trf-01`), so readings of one node are never
    counted as independent sources. An id without a node part is its own node."""
    m = re.match(pattern, sensor_id)
    return m.group(1) if m else sensor_id
