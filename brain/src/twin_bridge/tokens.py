"""STAND-IN permission token, until the real Guardian layer exists.

The Twin's `actuate` needs a token from Guardian for exactly one action, targets and params. With the Twin's
tokens.mode `unsigned`, it accepts the JWT-shaped token below with alg "none" and an empty signature (the same
shape the Twin team's own mock Guardian makes). A Twin in `signed` mode rejects it, which is the point: this is
NOT a permission, only a placeholder so the Brain-Twin path can be tested before the Guardian is built.
"""

from __future__ import annotations

import base64
import json
import uuid
from datetime import datetime, timedelta
from typing import Any


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def stand_in_token(clock: dict[str, Any], action: str, targets: list[str], params: dict[str, Any],
                   score: float = 0.9, lifetime_s: float = 60) -> tuple[str, str]:
    """(token, token_id). `clock` is the Twin's get_clock answer: token times use the Twin's simulated clock."""
    issued = datetime.fromisoformat(clock["time"].replace("Z", "+00:00"))
    token_id = f"brain-stand-in-{uuid.uuid4().hex[:10]}"
    claims = {"iss": "guardian", "aud": "twin", "jti": token_id, "run_id": clock["run_id"], "iat": _iso(issued),
              "exp": _iso(issued + timedelta(seconds=lifetime_s)), "action": action, "targets": sorted(targets),
              "params": params, "score": score, "score_scale": "0-1", "stand_in": "brain twin-bridge"}
    head = _b64url(json.dumps({"alg": "none", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64url(json.dumps(claims, separators=(",", ":")).encode())
    return f"{head}.{body}.", token_id
