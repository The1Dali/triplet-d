"""Run the Guardian bridge: python -m src.guardian_bridge (from brain/), or python run.py --real-guardian.

Connects the REAL Guardian (guardian/, contract 1.0) to the Brain's broker, in place of the mock Guardian:
the WebSocket /v1/ws/verdicts in one thread, GET /health and GET /v1/containment polled in the main loop, the
Brain's broker as the Guardian's account. See config/guardian-bridge.yaml.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
import urllib.error
import urllib.request
from typing import Any

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from src.common import config
from src.common.mqtt import BrainMqtt

from .service import GuardianBridge


class GuardianMqtt(BrainMqtt):
    """Same broker and TLS settings as the Brain, but the Guardian's broker account (it speaks as the Guardian)."""

    def _configure_security(self, c) -> None:
        super()._configure_security(c)
        auth = config.load("guardian-bridge")["mqtt"].get("auth", {})
        if auth.get("username"):
            c.username_pw_set(auth["username"], config.read_secret(auth.get("password_file")))


def secret(env: str, path: str | None) -> str:
    return (os.environ.get(env) or config.read_secret(path) or "").strip()


def get_json(url: str, api_key: str | None, timeout_s: float) -> dict[str, Any] | None:
    req = urllib.request.Request(url, headers={"X-API-Key": api_key} if api_key else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as r:
            body = json.loads(r.read().decode("utf-8"))
            return body if isinstance(body, dict) else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def ws_loop(bridge: GuardianBridge, url: str, api_key: str, waits: list[float], stop: threading.Event) -> None:
    """Keep /v1/ws/verdicts open; every message goes to the bridge. Reconnects with growing waits."""
    attempt = 0
    while not stop.is_set():
        try:
            with connect(url, additional_headers={"X-API-Key": api_key}, open_timeout=5) as ws:
                bridge.log.info("ws_connected", url=url.split("?")[0])
                attempt = 0
                while not stop.is_set():
                    try:
                        raw = ws.recv(timeout=1)
                    except TimeoutError:
                        continue
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        bridge.log.warning("ws_bad_message", size=len(raw))
                        continue
                    if isinstance(msg, dict):
                        bridge.on_ws(msg)
        except (OSError, WebSocketException, TimeoutError) as e:
            code = getattr(getattr(e, "rcvd", None), "code", None)
            bridge.log.warning("ws_unreachable", error=f"{type(e).__name__}: {str(e)[:120]}",
                               hint="wrong API key (BRAIN_API_KEY)" if code == 4401 else None)
        stop.wait(waits[min(attempt, len(waits) - 1)])
        attempt += 1


def main() -> None:
    cfg = config.load("guardian-bridge")
    gcfg = cfg["guardian"]
    base = (os.environ.get("GUARDIAN_URL") or gcfg["url"]).rstrip("/")
    api_key = secret("GUARDIAN_BRAIN_API_KEY", gcfg.get("api_key_file"))
    if not api_key:
        sys.exit(f"missing the Guardian's API key for the Brain: env GUARDIAN_BRAIN_API_KEY or "
                 f"{config.resolve(gcfg['api_key_file'])} (the Guardian's BRAIN_API_KEY)")
    verdict_key = secret("GUARDIAN_VERDICT_KEY", gcfg.get("verdict_key_file"))
    if gcfg.get("verify_signature", True) and not verdict_key:
        sys.exit(f"missing the Guardian's verdict key: env GUARDIAN_VERDICT_KEY or "
                 f"{config.resolve(gcfg['verdict_key_file'])} (the Guardian's GUARDIAN_HMAC_KEY), "
                 "or set guardian.verify_signature: false")
    text = config.read_secret(config.load("security")["hmac_keys"]["guardian"])
    if not text:
        sys.exit("missing HMAC key guardian-brain (run python tools/setup.py, see brain/README.md)")

    client: GuardianMqtt | None = None

    def publish(topic: str, payload: str, qos: int, retain: bool) -> None:
        client.publish(topic, payload, qos, retain)

    bridge = GuardianBridge(publish, key=text.encode("utf-8"),
                            verdict_key=verdict_key.encode("utf-8") if verdict_key else None, cfg=cfg)
    client = GuardianMqtt(cfg["mqtt"]["client_id"], will=(bridge.status_topic(), bridge.status_payload("offline"), 1, True),
                          logger=bridge.log)
    client.on_message = lambda topic, payload, retained: bridge.on_meta(payload) if topic == bridge.meta_topic() else None
    client.subscribe(bridge.meta_topic(), 1)
    client.start()

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    ws_url = base.replace("http://", "ws://").replace("https://", "wss://") + "/v1/ws/verdicts"
    waits = [float(w) for w in gcfg.get("reconnect_s", [1, 2, 5, 10])]
    threading.Thread(target=ws_loop, args=(bridge, ws_url, api_key, waits, stop), daemon=True).start()

    timeout = float(gcfg.get("timeout_s", 3))
    every_h, every_c = float(gcfg.get("health_every_s", 5)), float(gcfg.get("containment_every_s", 2))
    next_h = next_c = 0.0
    while not stop.wait(0.5):
        now = bridge.clock()
        if now >= next_h:
            bridge.on_health(get_json(base + "/health", None, timeout))
            next_h = now + every_h
        if now >= next_c and bridge.status != "offline":
            bridge.on_containment(get_json(base + "/v1/containment", api_key, timeout))
            next_c = now + every_c

    # clean stop: say offline ourselves (the Last Will only fires on a lost connection)
    info = client.publish(bridge.status_topic(), bridge.status_payload("offline"), 1, True)
    if client.connected.is_set():
        info.wait_for_publish(timeout=2)
    client.stop()
    bridge.log.info("bridge_stopped", **bridge.stats)


if __name__ == "__main__":
    main()
