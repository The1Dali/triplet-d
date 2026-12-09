"""The Brain link's real connection: MQTT over TLS to the Brain's broker, plus the Twin's own status.

MQTT is a publish/subscribe messaging system: a program posts a message to a named topic and the
broker (a server) forwards it to whoever listens. This file only publishes, never subscribes.

What it copies from the Brain's own mock Twin (brain/mocks/twin/__main__.py, brain/src/common/mqtt.py):
  - MQTT 3.1.1, TLS 1.2 or newer against the triplet CA, certificate AND host name verified.
  - Login with the broker account "twin" and the password in a file (stripped text).
  - A Last Will on twin/status: the broker publishes "offline" for us when our connection dies
    without a goodbye. Retained, QoS 1, sealed for the Brain and the Guardian.
  - "online" on every (re)connect, "offline" ourselves on a clean stop (a Last Will only fires on
    a lost connection).

What is different on purpose:
  - Readings are refused while the broker is unreachable (a ConnectionError the runner counts)
    instead of being queued: the Brain refuses a reading older than 10 s (E_STALE), so a queue
    replayed after a reconnect would only produce refusals.
  - The client id is "twin-link" (config), not "twin-mock", so the two never kick each other off.

paho-mqtt is an optional dependency (requirements-brainlink.txt) and is imported only when a real
client is built, so the rest of the Twin and its tests never need it.

Secrets: the password is read once, handed to the client and not kept. Nothing here logs or prints
a key or a password; a failed connection logs the broker's reason code only.
"""
from __future__ import annotations

import asyncio
import logging
import ssl
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from ..settings import ConfigError
from .config import BrainlinkConfig, resolve
from .runner import Message
from .seal import seal_multi

log = logging.getLogger("twin.brainlink.mqtt")

STATUS_TOPIC = "twin/status"      # brain/config/topics.yaml: twin_status, QoS 1, retained
ACK_TIMEOUT_S = 5.0               # how long a QoS 1 publish may wait for the broker's receipt
STOP_TIMEOUT_S = 2.0              # how long "offline" may wait for the broker's receipt on a clean stop
_SUCCESS = 0                      # paho's MQTT_ERR_SUCCESS


def load_password(path: str) -> str:
    """The broker password: file content, whitespace stripped (like the Brain's read_secret).

    Errors name the file, never its content.
    """
    p = resolve(path)
    try:
        text = p.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        raise ConfigError(f"Broker password file not found: {p} (copy it from the Brain's secrets folder)") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Broker password file cannot be read ({p}): {type(exc).__name__}") from None
    if not text:
        raise ConfigError(f"Broker password file is empty: {p}")
    return text


def _paho_client(client_id: str) -> Any:
    """A real paho client, built the way the Brain builds its own (MQTT 3.1.1, clean session)."""
    try:
        import paho.mqtt.client as paho
        from paho.mqtt.enums import CallbackAPIVersion
    except ImportError:
        raise ConfigError("The Brain link needs paho-mqtt. Install it with: "
                          "python -m pip install -r requirements-brainlink.txt") from None
    return paho.Client(CallbackAPIVersion.VERSION2, client_id=client_id, protocol=paho.MQTTv311, clean_session=True)


def _iso(seconds: float) -> str:
    moment = datetime.fromtimestamp(seconds, timezone.utc)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class PahoPublisher:
    """The runner's Publisher over a real broker connection.

        publisher = PahoPublisher(cfg, {"brain": key_a, "guardian": key_b})
        publisher.start()                      # connects in the background, reconnects on its own
        await publisher.publish(message)       # raises when it cannot be delivered
        await publisher.stop()                 # says offline, then disconnects
    """

    def __init__(
        self,
        cfg: BrainlinkConfig,
        keys: Mapping[str, bytes],
        *,
        client_factory: Callable[[str], Any] | None = None,
        clock: Callable[[], float] = time.time,
    ):
        broker = cfg.broker
        self._broker, self._keys, self._clock = broker, dict(keys), clock
        self._start_ms = int(clock() * 1000)
        self._status_count = 0
        self._twin_status = "online"                         # what twin/status says while we are connected
        self.connected = threading.Event()
        self.on_connected: list[Callable[[], None]] = []     # called after every (re)connect

        ca = resolve(broker.ca_file)
        if not ca.is_file():
            raise ConfigError(f"Broker CA certificate not found: {ca} (copy ca.crt from the Brain's secrets folder)")
        password = load_password(broker.password_file)

        client = (client_factory or _paho_client)(broker.client_id)
        client.tls_set(ca_certs=str(ca), cert_reqs=ssl.CERT_REQUIRED, tls_version=ssl.PROTOCOL_TLS_CLIENT)
        client.tls_insecure_set(False)                       # the host name must match the certificate
        client.username_pw_set(broker.username, password)
        client.will_set(STATUS_TOPIC, self.status_payload("offline"), qos=1, retain=True)
        client.reconnect_delay_set(min_delay=broker.reconnect_min_s, max_delay=broker.reconnect_max_s)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        self._client = client

    # ------------------------------------------------------------------ the Twin's own status
    def status_payload(self, status: str) -> str:
        """A sealed twin/status envelope. Every call gets a new id (the Brain refuses a repeated id for 60 s)."""
        body = {"id": f"twst-{self._start_ms}-{self._status_count}", "timestamp": _iso(self._clock()),
                "source": "twin", "status": status}
        self._status_count += 1
        return seal_multi(body, self._keys)

    def set_twin_status(self, status: str) -> None:
        """Say whether the Twin itself is reachable. The link stays connected to the broker while the Twin
        is down, so the Last Will never fires: without this the Brain sees the Twin online during a restart."""
        if status == self._twin_status:
            return
        self._twin_status = status
        if self.connected.is_set():
            try:
                self._client.publish(STATUS_TOPIC, self.status_payload(status), qos=1, retain=True)
            except Exception as exc:
                log.warning("could not publish %s (%s)", status, type(exc).__name__)
        log.warning("Twin %s: told the Brain on %s", status, STATUS_TOPIC)

    # ------------------------------------------------------------------ life cycle
    def start(self) -> None:
        """Connect in the background. paho's own thread retries with a growing wait until it succeeds."""
        self._client.connect_async(self._broker.host, self._broker.port, keepalive=self._broker.keepalive_s)
        self._client.loop_start()

    async def stop(self) -> None:
        """Say offline ourselves (a Last Will only fires on a lost connection), then leave."""
        try:
            if self.connected.is_set():
                info = self._client.publish(STATUS_TOPIC, self.status_payload("offline"), qos=1, retain=True)
                await asyncio.to_thread(self._acknowledged, info, STOP_TIMEOUT_S)
        except Exception as exc:                             # leaving must always finish
            log.warning("could not publish offline before leaving (%s)", type(exc).__name__)
        finally:
            self._client.disconnect()
            self._client.loop_stop()

    # ------------------------------------------------------------------ the Publisher interface
    async def publish(self, message: Message) -> None:
        """Hand one message to the broker. Anything that goes wrong raises, so the runner counts it."""
        if not self.connected.is_set():
            raise ConnectionError("not connected to the Brain broker")
        info = self._client.publish(message.topic, message.payload, qos=message.qos, retain=message.retain)
        if info.rc != _SUCCESS:
            raise ConnectionError(f"the broker connection refused the publish (paho code {info.rc})")
        if message.qos > 0 and not await asyncio.to_thread(self._acknowledged, info, ACK_TIMEOUT_S):
            raise TimeoutError(f"no receipt from the broker for {message.topic} within {ACK_TIMEOUT_S:g} s")

    @staticmethod
    def _acknowledged(info: Any, timeout: float) -> bool:
        try:
            info.wait_for_publish(timeout=timeout)
        except (ValueError, RuntimeError):                   # paho: queue full or message not accepted
            return False
        return bool(info.is_published())

    # ------------------------------------------------------------------ paho callbacks (paho's thread)
    def _on_connect(self, client: Any, userdata: Any, flags: Any, reason_code: Any, properties: Any = None) -> None:
        if reason_code.is_failure:
            log.error("the Brain broker refused the connection (%s)", reason_code)
            return
        self.connected.set()
        try:
            client.publish(STATUS_TOPIC, self.status_payload(self._twin_status), qos=1, retain=True)
        except Exception as exc:
            log.warning("could not publish %s (%s)", self._twin_status, type(exc).__name__)
        log.info("connected to the Brain broker at %s:%s", self._broker.host, self._broker.port)
        for hook in self.on_connected:
            try:
                hook()
            except Exception as exc:                         # a hook must never stop the connection
                log.warning("a connect hook failed (%s)", type(exc).__name__)

    def _on_disconnect(self, client: Any, userdata: Any, flags: Any, reason_code: Any = None, properties: Any = None) -> None:
        self.connected.clear()
        log.warning("disconnected from the Brain broker (%s)", reason_code)
