"""Run the Twin bridge: python -m src.twin_bridge (from brain/). Start the real Twin and the broker first.

Needs the Twin's key for the Brain: env TWIN_KEY_CITY_BRAIN, or the file named in config/twin-bridge.yaml
(twin.key_file). Twin address: env TWIN_URL or twin.url.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from src.common import config
from src.common.mqtt import BrainMqtt

from .gate import GuardianUnreachable
from .service import BridgeService, TwinCallError


class BridgeMqtt(BrainMqtt):
    """Same broker and TLS settings as the Brain, but the Twin's broker account (it speaks as the Twin)."""

    def _configure_security(self, c) -> None:
        super()._configure_security(c)
        auth = config.load("twin-bridge")["mqtt"].get("auth", {})
        if auth.get("username"):
            c.username_pw_set(auth["username"], config.read_secret(auth.get("password_file")))


class TwinSession:
    """One MCP session to the Twin with the Brain's key. Calls are serialised and time-limited."""

    def __init__(self, url: str, key: str, timeout_s: float):
        self.url, self.key, self.timeout_s = url.rstrip("/"), key, timeout_s
        self._lock = asyncio.Lock()

    async def __aenter__(self) -> "TwinSession":
        self._http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {self.key}"})
        await self._http.__aenter__()
        self._client = Client(streamable_http_client(self.url + "/mcp", http_client=self._http))
        try:
            await asyncio.wait_for(self._client.__aenter__(), self.timeout_s)
        except BaseException:
            await self._http.__aexit__(None, None, None)
            raise
        return self

    async def __aexit__(self, *exc) -> None:
        try:
            await self._client.__aexit__(*exc)
        finally:
            await self._http.__aexit__(*exc)

    async def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        async with self._lock:
            try:
                result = await asyncio.wait_for(self._client.call_tool(tool, args), self.timeout_s)
            except (TimeoutError, OSError, httpx2.HTTPError) as e:
                raise TwinCallError(f"{tool}: {type(e).__name__}") from e
        if result.is_error:
            text = result.content[0].text if result.content else "no message"
            code = text.split(":", 1)[0] if ":" in text and text.split(":", 1)[0].isupper() else None
            raise TwinCallError(f"{tool}: {text}", code)
        return result.structured_content or {}


def twin_key(cfg: dict[str, Any]) -> str:
    key = os.environ.get(cfg["twin"]["key_env"]) or config.read_secret(cfg["twin"].get("key_file"))
    if not key:
        sys.exit(f"missing the Twin's key for the Brain: set {cfg['twin']['key_env']} or write it to "
                 f"{config.resolve(cfg['twin']['key_file'])} (ask the Twin team)")
    return key


async def run(service: BridgeService, cfg: dict[str, Any], stop: asyncio.Event,
              pending: asyncio.Queue) -> None:
    tcfg = cfg["twin"]
    url = os.environ.get("TWIN_URL") or tcfg["url"]
    key = twin_key(cfg)
    poll_s, offline_after = float(tcfg["poll_s"]), float(tcfg["offline_after_s"])
    last_error: str | None = None
    while not stop.is_set():
        try:
            async with TwinSession(url, key, float(tcfg["call_timeout_s"])) as twin:
                nodes = (await twin.call("list_nodes", {}))["nodes"]
                actions = await twin.call("list_actions", {})
                clock = await twin.call("get_clock", {})
                service.load_city(nodes, actions, clock.get("run_id"))
                last_error = None
                failing_since: float | None = None
                worker = asyncio.create_task(_commands(twin, service, pending))
                try:
                    while not stop.is_set():
                        try:
                            service.relay_batch(await twin.call("get_readings", {}))
                            failing_since = None
                        except TwinCallError as e:
                            failing_since = failing_since or service.clock()
                            if service.clock() - failing_since >= offline_after:
                                service.set_offline(str(e))
                                raise
                        try:
                            await asyncio.wait_for(stop.wait(), poll_s)
                        except TimeoutError:
                            pass
                finally:
                    worker.cancel()
        except Exception as e:                            # Twin down or restarted: offline, then try again
            reason = _cause(e)
            if reason != last_error:                      # say why, once per new reason (e.g. HTTP 421: the
                service.log.warning("twin_unreachable", url=url, error=reason)   # Twin refuses our Host name)
                last_error = reason
            service.set_offline(reason)
            try:
                await asyncio.wait_for(stop.wait(), 2.0)
            except TimeoutError:
                pass


def _cause(e: BaseException) -> str:
    """The innermost error of an exception group (the MCP client wraps everything in TaskGroups)."""
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    return f"{type(e).__name__}: {e}"[:300]


def guardian_poster(cfg: dict[str, Any]):
    """The Guardian gate's HTTP: an async post(path, body) -> (status, JSON body). Unreachable -> GuardianUnreachable."""
    gcfg = cfg.get("guardian_gate") or {}
    bcfg = config.load("guardian-bridge")["guardian"]
    url = (os.environ.get("GUARDIAN_URL") or gcfg.get("url") or bcfg["url"]).rstrip("/")
    key = os.environ.get("GUARDIAN_BRAIN_API_KEY") or config.read_secret(gcfg.get("api_key_file") or bcfg.get("api_key_file"))
    if not key:
        sys.exit("guardian_gate is on but the Guardian's BRAIN_API_KEY is missing (env GUARDIAN_BRAIN_API_KEY)")
    timeout = float(gcfg.get("timeout_s", 3))

    async def post(path: str, body: dict[str, Any]) -> tuple[int, Any]:
        try:
            async with httpx2.AsyncClient(timeout=timeout) as http:
                r = await http.post(url + path, json=body, headers={"X-API-Key": key})
        except httpx2.HTTPError as e:
            raise GuardianUnreachable(f"{type(e).__name__}") from e
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None
    return post


async def _commands(twin: TwinSession, service: BridgeService, pending: asyncio.Queue) -> None:
    while True:
        cmd, req = await pending.get()
        await service.execute(twin.call, cmd, req)


def main() -> None:
    cfg = dict(config.load("twin-bridge"))
    for env, key in (("TWIN_BRIDGE_MODE", "mode"), ("TWIN_BRIDGE_PUBLISH_CITY", "publish_city"),
                     ("TWIN_BRIDGE_PUBLISH_READINGS", "publish_readings"),
                     ("TWIN_BRIDGE_PUBLISH_CALLS", "publish_calls")):
        if os.environ.get(env):
            cfg[key] = os.environ[env]
    if os.environ.get("TWIN_BRIDGE_GUARDIAN_GATE"):
        cfg["guardian_gate"] = {**(cfg.get("guardian_gate") or {}), "enabled": os.environ["TWIN_BRIDGE_GUARDIAN_GATE"]}
    security = config.load("security")
    text = config.read_secret(security["hmac_keys"]["twin"])
    if not text:
        sys.exit("missing HMAC key twin-brain (run python tools/setup.py, see brain/README.md)")
    gtext = config.read_secret(cfg["mqtt"].get("guardian_key_file"))
    twin_key(cfg)                                         # fail early and clearly

    client: BridgeMqtt | None = None

    def publish(topic: str, payload: str, qos: int, retain: bool) -> None:
        client.publish(topic, payload, qos, retain)

    lcfg = cfg.get("logging", {})
    from src.common.log import EventLogger
    log = EventLogger("twin-bridge", lcfg.get("file"))
    service = BridgeService(publish, key=text.encode("utf-8"),
                            guardian_key=gtext.encode("utf-8") if gtext else None, cfg=cfg, logger=log)
    if service.gate is not None:
        service.guardian_post = guardian_poster(cfg)
        log.info("guardian_gate_on", note="every command asks POST /v1/actuator-calls first")

    loop = asyncio.new_event_loop()
    stop = asyncio.Event()
    pending: asyncio.Queue = asyncio.Queue()

    def on_message(topic: str, payload: bytes, retained: bool) -> None:   # paho thread
        job = service.handle(topic, payload, retained)
        if job is not None:
            loop.call_soon_threadsafe(pending.put_nowait, job)

    # the Last Will says "Twin offline": only when this bridge is the one that says the Twin is online
    will = (service.status_topic(), service.status_payload("offline"), 1, True) if service.publishes_readings else None
    client = BridgeMqtt(cfg["mqtt"]["client_id"], will=will, logger=log)
    client.on_message = on_message
    client.on_connected.append(service.announce)
    for topic, qos in service.subscriptions():
        client.subscribe(topic, qos)
    client.start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    try:
        loop.run_until_complete(run(service, cfg, stop, pending))
    finally:
        if service.publishes_readings:
            info = client.publish(service.status_topic(), service.status_payload("offline"), 1, True)
            if client.connected.is_set():
                info.wait_for_publish(timeout=2)
        client.stop()
        loop.close()
        log.info("bridge_stopped", **service.stats)


if __name__ == "__main__":
    main()
