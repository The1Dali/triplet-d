"""The relay's small web app: /health, plus the door for the Guardian's containment orders (POST /tools/{action}).

    python -m twin.relay            (settings: config/relay.yaml, secrets: see secrets.py)
"""
import asyncio
import contextlib
import hmac
import json
import logging
import math
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .. import __version__
from ..generator import generate
from ..settings import load_config
from .city import node_zones
from .commands import device_for_sensor, tool_for_action, twin_args
from .config import RelayConfig, load_relay_config
from .secrets import RelaySecrets, load_relay_secrets
from .sender import Sender
from .twin_reader import TwinReader

log = logging.getLogger("twin.relay")

MAX_BODY_BYTES = 64 * 1024


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite number in the body")
    return value


def _reject_constant(text: str) -> Any:
    raise ValueError(f"non-finite number in the body: {text}")


def create_relay_app(config: RelayConfig | None = None, secrets: RelaySecrets | None = None, *,
                     start_sender: bool = True, twin_caller=None) -> FastAPI:
    config = config or load_relay_config()
    secrets = secrets or load_relay_secrets()
    twin_config = load_config()
    zones, fingerprint = node_zones(twin_config)
    topology, _layout = generate(twin_config)
    node_sensors = {node.node_id: {sensor.name for sensor in node.sensors} for node in topology.nodes}
    sender = Sender(config, secrets, zones, fingerprint)

    if twin_caller is None:
        async def default_twin_caller(tool: str, args: dict[str, Any]) -> dict[str, Any]:
            async with TwinReader(config.twin.url, secrets.relay_key.get_secret_value()) as twin:
                return await twin.call(tool, args)
        twin_caller = default_twin_caller

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(sender.run_forever()) if start_sender else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await sender.close()

    app = FastAPI(title="Twin relay", version=__version__, lifespan=lifespan)
    app.state.sender, app.state.config = sender, config

    @app.get("/health")
    async def health():
        """No key needed. Counters and states only: never a secret, never a reading."""
        status = sender.status()
        ok = status["twin"] == "ok" and not status["guardian"].startswith(("refused", "answered"))
        return {"status": "ok" if ok else "degraded", "service": "twin-relay", "version": __version__,
                "guardian_url": config.guardian.url, "sender": status}

    @app.post("/tools/{action}")
    async def tools(action: str, request: Request):
        """The Guardian's containment orders: one action, its Twin devices, checked before anything reaches the Twin."""
        tools_key = secrets.tools_key.get_secret_value() if secrets.tools_key is not None else None
        if tools_key is None:
            log.warning("tools %r: rejected (DOOR_DISABLED)", action)
            return JSONResponse({"status": "rejected", "code": "DOOR_DISABLED"}, status_code=503)
        provided = request.headers.get("X-API-Key")
        if provided is None or not hmac.compare_digest(provided.encode("utf-8"), tools_key.encode("utf-8")):
            log.warning("tools %r: rejected (UNAUTHORIZED)", action)
            return JSONResponse({"status": "rejected", "code": "UNAUTHORIZED"}, status_code=401)

        tool = tool_for_action(action)
        if tool is None:
            log.warning("tools %r: rejected (UNKNOWN_ACTION)", action)
            return JSONResponse({"status": "rejected", "code": "UNKNOWN_ACTION"}, status_code=404)

        length = request.headers.get("content-length")
        if length is not None:
            try:
                if int(length) > MAX_BODY_BYTES:
                    log.warning("tools %r: rejected (BODY_TOO_LARGE)", action)
                    return JSONResponse({"status": "rejected", "code": "BODY_TOO_LARGE"}, status_code=413)
            except ValueError:
                pass
        raw = await request.body()
        if len(raw) > MAX_BODY_BYTES:
            log.warning("tools %r: rejected (BODY_TOO_LARGE)", action)
            return JSONResponse({"status": "rejected", "code": "BODY_TOO_LARGE"}, status_code=413)
        try:
            body = json.loads(raw, parse_float=_finite_float, parse_constant=_reject_constant)
        except (TypeError, ValueError, RecursionError):
            log.warning("tools %r: rejected (BAD_REQUEST)", action)
            return JSONResponse({"status": "rejected", "code": "BAD_REQUEST"}, status_code=400)
        if not isinstance(body, dict):
            log.warning("tools %r: rejected (BAD_REQUEST)", action)
            return JSONResponse({"status": "rejected", "code": "BAD_REQUEST"}, status_code=400)

        sensor_id = body.get("actuator_id")
        if not isinstance(sensor_id, str) or not sensor_id:
            params = body.get("params")
            sensor_id = params.get("device_id") if isinstance(params, dict) else None
        device_ids = device_for_sensor(sensor_id, config, node_sensors)
        if device_ids is None:
            log.warning("tools %s sensor %r: rejected (UNKNOWN_DEVICE)", action, sensor_id)
            return JSONResponse({"status": "rejected", "code": "UNKNOWN_DEVICE"}, status_code=422)

        reason = body.get("justification")
        args = twin_args(tool, device_ids, reason)
        try:
            result = await twin_caller(tool, args)
        except Exception as exc:
            log.warning("tools %s sensor %r: error (TWIN_UNREACHABLE) %s: %s", action, sensor_id, type(exc).__name__, exc)
            return JSONResponse({"status": "error", "code": "TWIN_UNREACHABLE"}, status_code=502)
        try:
            if not isinstance(result, dict):
                raise TypeError(f"the Twin's reply is {type(result).__name__}, not an object")
            # isolate/quarantine say "applied" or "rejected"; release_device only lists what it released, so a
            # successful release is an applied order too.
            twin_status = result.get("status", "applied")
            if not isinstance(twin_status, str):
                raise TypeError(f"the Twin's status is {type(twin_status).__name__}, not text")
        except Exception as exc:
            log.warning("tools %s sensor %r: error (TWIN_UNREACHABLE) %s: %s", action, sensor_id, type(exc).__name__, exc)
            return JSONResponse({"status": "error", "code": "TWIN_UNREACHABLE"}, status_code=502)

        reply = {"status": "ok" if twin_status == "applied" else twin_status, "twin_status": twin_status}
        if "changed" in result:
            reply["changed"] = result["changed"]
        if "code" in result:
            reply["code"] = result["code"]
        log.info("tools %s sensor %r: %s", action, sensor_id, reply["status"])
        return reply

    return app
