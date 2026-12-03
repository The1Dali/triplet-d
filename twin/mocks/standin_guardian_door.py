"""STAND-IN for the Guardian's reading door. Written from the Guardian's Interface Card 1.0, NOT from his code.

It exists so the relay can be tested, and shown, when his Guardian is not running. It judges nothing: a reading that passes
the rules the card states gets the verdict `trusted` with the field `"stand_in": true`, so no log can mistake it for his.
Rules taken from the card: X-API-Key, contract_version "1.0", the fields of each sensor type, HMAC-SHA256 over the sorted,
space-free JSON without `hmac`, sequence_no strictly rising per sensor (a replay is `untrusted`), `sequence_reset: true`
accepted only with a newer timestamp, timestamp within 30 s of ITS clock, at most 1000 envelopes per request.
It has its own copy of the signature code on purpose, so a mistake in the relay's code cannot hide behind shared code.

    TWIN_API_KEY=... TWIN_HMAC_KEY=... python mocks/standin_guardian_door.py --port 8100
"""
import argparse
import hashlib
import hmac
import json
import os
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

FIELDS = {"traffic_camera": {"vehicle_count": (int, 0, None), "avg_speed_kmh": (float, 0, 200), "congestion_score": (float, 0, 1)},
          "water_level": {"level_m": (float, 0, None)}, "flow_meter": {"flow_rate_m3s": (float, 0, None)}}
REQUIRED = {"contract_version", "sensor_id", "sensor_type", "zone_id", "timestamp", "sequence_no", "value", "sequence_reset", "hmac"}


def _error(code: str, message: str, field: str | None = None) -> dict:
    return {"error": {"error": code, "message": message, "field": field}}


def create_app(api_key: str, hmac_key: str, clock=None, window_s: float = 30.0) -> FastAPI:
    now = clock or (lambda: datetime.now(timezone.utc))
    app = FastAPI(title="STAND-IN Guardian reading door")
    seen: dict[str, tuple[int, datetime]] = {}
    app.state.received = []

    def verdict(env: dict, status: str, reasons: list[str]) -> dict:
        return {"verdict": {"verdict_id": f"standin-{len(app.state.received)}", "reading_ref": {"sensor_id": env.get("sensor_id"), "sequence_no": env.get("sequence_no")},
                            "status": status, "trust_score": 0.9 if status == "trusted" else 0.1, "reasons": reasons, "layer_results": [],
                            "action_taken": None, "threat_level": "normal", "ts": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "signature": "", "stand_in": True}}

    def judge(env) -> dict:
        if not isinstance(env, dict) or not REQUIRED <= set(env):
            return _error("schema_invalid", "missing fields", "envelope")
        if env["contract_version"] != "1.0":
            return _error("contract_version_mismatch", f"contract_version {env['contract_version']!r} is not supported", "contract_version")
        spec = FIELDS.get(env["sensor_type"])
        value = env["value"]
        if spec is None or not isinstance(value, dict) or set(value) != set(spec):
            return _error("schema_invalid", "value must contain exactly the fields of the sensor type", "value")
        for name, (kind, low, high) in spec.items():
            v = value[name]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or (kind is int and not isinstance(v, int)):
                return _error("schema_invalid", f"{name} has the wrong type", f"value.{name}")
            if v < low or (high is not None and v > high):
                return _error("schema_invalid", f"{name} out of range", f"value.{name}")
        app.state.received.append(env)
        body = {k: v for k, v in env.items() if k != "hmac"}
        expected = hmac.new(hmac_key.encode(), json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, str(env["hmac"])):
            return verdict(env, "untrusted", ["hmac_invalid"])
        try:
            stamp = datetime.fromisoformat(env["timestamp"]).astimezone(timezone.utc)
        except ValueError:
            return _error("schema_invalid", "timestamp is not ISO-8601", "timestamp")
        if abs((stamp - now()).total_seconds()) > window_s:
            return verdict(env, "untrusted", ["timestamp_out_of_window"])
        last = seen.get(env["sensor_id"])
        if last and env["sequence_no"] <= last[0] and not (env["sequence_reset"] and stamp > last[1]):
            return verdict(env, "untrusted", ["replay"])
        seen[env["sensor_id"]] = (env["sequence_no"], stamp)
        return verdict(env, "trusted", [])

    @app.post("/v1/readings")
    async def readings(request: Request):
        if request.headers.get("x-api-key") != api_key:
            return JSONResponse(_error("auth_required", "missing or wrong X-API-Key")["error"], status_code=401)
        body = await request.json()
        items = body if isinstance(body, list) else [body]
        if len(items) > 1000:
            return JSONResponse(_error("batch_too_large", "at most 1000 envelopes per request")["error"], status_code=422)
        return {"results": [judge(i) for i in items]}

    @app.get("/health")
    async def health():
        return {"status": "ok", "stand_in": True, "received": len(app.state.received)}

    return app


if __name__ == "__main__":
    import uvicorn
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8100)
    a = ap.parse_args()
    uvicorn.run(create_app(os.environ["TWIN_API_KEY"], os.environ["TWIN_HMAC_KEY"]), host=a.host, port=a.port)
