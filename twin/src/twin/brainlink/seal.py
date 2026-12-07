"""The Brain's message envelopes: {"v": 1, "body": "<JSON text>", "hmac": "<hex>"}.

The HMAC is computed over the exact body text, so the JSON formatting of the envelope around it
never matters. A message read by several layers carries one HMAC per layer in "hmacs".

    brain/src/common/envelope.py and the Brain's interface card, section 4.2 / annex B.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
from typing import Any

ENVELOPE_VERSION = 1
MAX_PAYLOAD_BYTES = 16384


class EnvelopeError(Exception):
    """Raised with an error code (E_FORMAT or E_AUTH) when an envelope is refused."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def body_text(body: dict[str, Any]) -> str:
    """Compact JSON text of a body with sorted keys, the text that is signed.

    NaN and infinity are refused (ValueError): they are not valid JSON and must never be sent.
    """
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def sign(text: str, key: bytes) -> str:
    """HMAC-SHA256 of the UTF-8 bytes of `text`, 64 lowercase hex characters."""
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()


def seal_single(body: dict[str, Any], key: bytes) -> str:
    """Envelope for one receiver."""
    text = body_text(body)
    return json.dumps({"v": ENVELOPE_VERSION, "body": text, "hmac": sign(text, key)})


def seal_multi(body: dict[str, Any], keys: dict[str, bytes]) -> str:
    """Envelope for several receivers: one HMAC per receiving layer."""
    text = body_text(body)
    hmacs = {layer: sign(text, key) for layer, key in keys.items()}
    return json.dumps({"v": ENVELOPE_VERSION, "body": text, "hmacs": hmacs})


def _refuse_constant(name: str) -> Any:
    """Called by the JSON parser for NaN, Infinity and -Infinity."""
    raise ValueError(f"non-finite number {name}")


def _finite_float(text: str) -> float:
    """Called by the JSON parser for every number with a fraction or exponent (1e999 becomes infinity)."""
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite number")
    return value


def _loads(text: str | bytes, what: str) -> Any:
    try:
        return json.loads(text, parse_constant=_refuse_constant, parse_float=_finite_float)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise EnvelopeError("E_FORMAT", f"{what} is not valid JSON: {type(exc).__name__}") from None


def open_envelope(payload: bytes | str, key: bytes, layer: str) -> dict[str, Any]:
    """Check an incoming envelope and return its body as a dict.

    Order: size cap, outer JSON, shape, signature, and only then the body is parsed.
    Every refusal is an EnvelopeError; nothing else may escape for a hostile payload.
    """
    if not isinstance(payload, (bytes, str)):
        raise EnvelopeError("E_FORMAT", "envelope must be text or bytes")
    size = len(payload.encode("utf-8", "surrogatepass")) if isinstance(payload, str) else len(payload)
    if size > MAX_PAYLOAD_BYTES:
        raise EnvelopeError("E_FORMAT", f"envelope is larger than {MAX_PAYLOAD_BYTES} bytes")
    env = _loads(payload, "envelope")
    if not isinstance(env, dict):
        raise EnvelopeError("E_FORMAT", "envelope is not a JSON object")
    if env.get("v") != ENVELOPE_VERSION:
        raise EnvelopeError("E_FORMAT", f"unsupported envelope version {repr(env.get('v'))[:40]}")
    body = env.get("body")
    if not isinstance(body, str):
        raise EnvelopeError("E_FORMAT", "envelope `body` must be a JSON text string")
    tag, tags = env.get("hmac"), env.get("hmacs")
    if tag is not None and not isinstance(tag, str):
        raise EnvelopeError("E_FORMAT", "envelope `hmac` must be a string")
    if tags is not None and not (isinstance(tags, dict) and all(isinstance(v, str) for v in tags.values())):
        raise EnvelopeError("E_FORMAT", "envelope `hmacs` must map layer names to strings")
    actual = tag if tag is not None else (tags.get(layer) if tags is not None else None)
    if not actual:
        raise EnvelopeError("E_AUTH", "HMAC missing")
    try:
        expected = sign(body, key).encode("ascii")
        given = actual.lower().encode("utf-8")
    except UnicodeEncodeError:
        # A lone surrogate (JSON "\ud800") cannot be written as UTF-8. Refuse it cleanly.
        raise EnvelopeError("E_FORMAT", "envelope text contains an invalid character") from None
    if not hmac.compare_digest(expected, given):
        raise EnvelopeError("E_AUTH", "HMAC does not match the body")
    parsed = _loads(body, "envelope `body`")
    if not isinstance(parsed, dict):
        raise EnvelopeError("E_FORMAT", "envelope `body` is not a JSON object")
    return parsed