"""Guardian bridge core: the real Guardian's wire messages -> the Brain's guardian/* messages.

No network and no broker here (testable as is): __main__ feeds it the WebSocket messages and the REST answers,
and everything goes out through `publish(topic, payload, qos, retain)`, sealed with the guardian-brain key and
shaped like the mock Guardian's (VerdictBody, QuarantineBody, StatusBody in src/common/models.py).

    on_ws(msg)             {"type": "verdict", "verdict": {...}} / {"type": "alert", "alert": {...}}
    on_containment(body)   GET /v1/containment answer, or None when the call failed
    on_health(body)        GET /health answer, or None when the Guardian is unreachable
    on_meta(payload)       twin/meta (the sensors the Brain knows)

Verdicts are never re-sent by the bridge: each one reaches the Brain when the Guardian makes it (every reading the
relay sends, 5-10 s per sensor), so its arrival time is its age (safety rule S8) and a Guardian that stops judging
a sensor is not hidden.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from typing import Any, Callable

from src.common import config
from src.common.envelope import EnvelopeError, parse_envelope, seal
from src.common.ids import IdGenerator
from src.common.log import EventLogger, iso_utc

from .mapping import GuardianIds

Publisher = Callable[[str, str, int, bool], None]   # topic, payload, qos, retain


def canonical_json(obj: dict[str, Any], exclude: str | None = None) -> bytes:
    """The Guardian's canonical form (guardian/src/guardian/trust/signer.py): sorted keys, no spaces, UTF-8."""
    body = {k: v for k, v in obj.items() if k != exclude}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def verdict_signature_ok(verdict: dict[str, Any], key: bytes) -> bool:
    sig = verdict.get("signature")
    if not isinstance(sig, str):
        return False
    want = hmac.new(key, canonical_json(verdict, exclude="signature"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, sig.lower())


class GuardianBridge:
    def __init__(
        self,
        publish: Publisher,
        *,
        key: bytes,
        verdict_key: bytes | None,
        cfg: dict[str, Any] | None = None,
        topics_cfg: dict[str, Any] | None = None,
        clock: Callable[[], float] = time.time,
        logger: EventLogger | None = None,
    ):
        self.cfg = cfg or config.load("guardian-bridge")
        topics = topics_cfg or config.load("topics")
        self.routes = topics["external_in"]
        self._publish = publish
        self._key = key
        self._verdict_key = verdict_key
        self.clock = clock
        lcfg = self.cfg.get("logging", {})
        self.log = logger or EventLogger("guardian-bridge", lcfg.get("file"))
        self.ids = IdGenerator(f"gbr-{int(clock())}")      # a restarted bridge never repeats an id (E_REPLAY)
        self.map = GuardianIds(self.cfg["sensors"], self.cfg.get("zones"))
        self.status_map: dict[str, str] = dict(self.cfg["verdicts"])
        self.verify = bool(self.cfg["guardian"].get("verify_signature", True)) and verdict_key is not None
        self.only_known = bool(self.cfg.get("only_known_sensors", True))
        self.known: set[str] | None = None                 # Brain sensor and device ids from twin/meta
        self.known_zones: set[str] | None = None           # Brain zone ids from twin/meta
        self._contained: dict[str, str] = {}               # brain device id -> reason, as last sent
        self.status: str | None = None
        self._lock = threading.RLock()
        self.stats = {"verdicts": 0, "published": 0, "bad_signature": 0, "unmapped": 0, "unknown_to_brain": 0,
                      "alerts": 0}

    # --- topics ----------------------------------------------------------------------

    def _route(self, kind: str, **fields: str) -> tuple[str, int]:
        r = self.routes[kind]
        return r["pattern"].format(**fields), int(r["qos"])

    def status_topic(self) -> str:
        return self._route("guardian_status")[0]

    def meta_topic(self) -> str:
        return self.routes["meta"]["pattern"]

    def _body(self, **fields: Any) -> dict[str, Any]:
        return {"id": self.ids.next(), "timestamp": iso_utc(self.clock()), "source": "guardian", **fields}

    def _send(self, topic: str, qos: int, body: dict[str, Any]) -> None:
        self._publish(topic, seal(body, self._key), qos, True)
        self.stats["published"] += 1

    def status_payload(self, status: str) -> str:
        return seal(self._body(status=status), self._key)

    # --- inputs ----------------------------------------------------------------------

    def on_meta(self, payload: bytes | str) -> None:
        """twin/meta: which sensors and devices the Brain knows (its input refuses others)."""
        try:
            env = parse_envelope(payload)
            body = json.loads(env.body)
        except (EnvelopeError, ValueError, TypeError):
            return
        ids = {s.get("sensor_id") for s in body.get("sensors", [])}
        ids |= {a.get("actuator_id") for a in body.get("actuators", [])}
        ids |= {u.get("unit_id") for u in body.get("units", [])}
        with self._lock:
            self.known = {i for i in ids if i}
            self.known_zones = {z.get("zone_id") for z in body.get("zones", []) if z.get("zone_id")}
        self.log.info("city_known", sensors=len(body.get("sensors", [])))

    def on_ws(self, msg: dict[str, Any]) -> int:
        kind = msg.get("type")
        if kind == "verdict" and isinstance(msg.get("verdict"), dict):
            return self.on_verdict(msg["verdict"])
        if kind == "alert" and isinstance(msg.get("alert"), dict):
            return self.on_alert(msg["alert"])
        return 0

    def on_verdict(self, v: dict[str, Any]) -> int:
        """One Guardian verdict -> one guardian/verdict per Brain sensor behind it. Returns messages sent."""
        with self._lock:
            self.stats["verdicts"] += 1
            if self.verify and not verdict_signature_ok(v, self._verdict_key):
                self.stats["bad_signature"] += 1
                self.log.warning("verdict_bad_signature", verdict_id=v.get("verdict_id"),
                                 sensor_id=(v.get("reading_ref") or {}).get("sensor_id"))
                return 0
            gid = (v.get("reading_ref") or {}).get("sensor_id")
            status = v.get("status")
            verdict = self.status_map.get(status)
            brain_ids = self.map.brain_sensors(gid) if isinstance(gid, str) else []
            if not brain_ids or verdict is None:
                self.stats["unmapped"] += 1
                return 0
            reasons = [str(r) for r in v.get("reasons") or []]
            fields = {"verdict": verdict, "reason": ", ".join(reasons) or status,
                      "trust_score": v.get("trust_score"),
                      "details": f"{gid} {status} ({v.get('verdict_id')}, threat {v.get('threat_level')})"[:300]}
            sent = 0
            for sid in brain_ids:
                if self.only_known and (self.known is None or sid not in self.known):
                    self.stats["unknown_to_brain"] += 1
                    continue
                topic, qos = self._route("verdict", sensor_id=sid)
                self._send(topic, qos, self._body(sensor_id=sid, **{k: x for k, x in fields.items() if x is not None}))
                sent += 1
            if verdict != "trusted":
                self.log.info("guardian_verdict", sensor_id=gid, status=status, verdict=verdict,
                              brain_ids=brain_ids, reasons=reasons, verdict_id=v.get("verdict_id"))
            return sent

    def on_alert(self, a: dict[str, Any]) -> int:
        """A Guardian alert -> guardian/alert/{brain zone}: the Brain shows it on the timeline. Returns messages sent."""
        self.stats["alerts"] += 1
        zone = self.map.brain_zone(a.get("zone_id")) or "city"
        devices: list[str] = []
        for ev in a.get("evidence") or []:
            for did in self.map.brain_devices(str(ev.get("device_id") or ev.get("source") or "")):
                if did not in devices:
                    devices.append(did)
        self.log.warning("guardian_alert", alert_id=a.get("alert_id"), type=a.get("type"), zone_id=zone,
                         guardian_zone=a.get("zone_id"), threat_level=a.get("threat_level"),
                         suggested=a.get("suggested_response"), devices=devices)
        with self._lock:
            if self.only_known and zone != "city" and (self.known_zones is None or zone not in self.known_zones):
                return 0                                   # the Brain refuses a zone it does not know
            topic, qos = self._route("guardian_alert", zone_id=zone)
            body = self._body(alert_id=str(a.get("alert_id") or "alert"), type=str(a.get("type") or "alert"),
                              zone_id=zone, threat_level=a.get("threat_level"),
                              summary=str(a.get("suggested_response") or a.get("type") or "")[:200],
                              devices=[d for d in devices if self.known is None or d in self.known][:10])
            self._publish(topic, seal({k: v for k, v in body.items() if v is not None}, self._key), qos, False)
            self.stats["published"] += 1
        return 1

    def on_containment(self, body: dict[str, Any] | None) -> int:
        """GET /v1/containment -> guardian/quarantine: quarantined for each new device, released for each gone."""
        if body is None:
            return 0
        now: dict[str, str] = {}
        for rec in body.get("active", []):
            if not rec.get("active", True):
                continue
            reason = f"{rec.get('kind')}: {rec.get('reason')}"
            for did in self.map.brain_devices(str(rec.get("device_id", ""))):
                now.setdefault(did, reason)
        sent = 0
        with self._lock:
            for did, reason in now.items():
                if did in self._contained or (self.only_known and (self.known is None or did not in self.known)):
                    continue
                topic, qos = self._route("quarantine", device_id=did)
                self._send(topic, qos, self._body(device_id=did, state="quarantined", reason=reason[:200]))
                self._contained[did] = reason
                self.log.warning("guardian_quarantine", device_id=did, reason=reason)
                sent += 1
            for did in [d for d in self._contained if d not in now]:
                topic, qos = self._route("quarantine", device_id=did)
                self._send(topic, qos, self._body(device_id=did, state="released", reason="released by Guardian"))
                del self._contained[did]
                self.log.info("guardian_release", device_id=did)
                sent += 1
        return sent

    def on_health(self, body: dict[str, Any] | None) -> str:
        """GET /health -> guardian/status (only on change)."""
        if body is None:
            status = "offline"
        else:
            status = "online" if body.get("status") == "ok" else "degraded"
        with self._lock:
            if status != self.status:
                self.status = status
                self._send(self.status_topic(), self._route("guardian_status")[1], self._body(status=status))
                self.log.warning("guardian_status", status=status,
                                 twin=(body or {}).get("twin"), sensors=(body or {}).get("sensors"))
        return status
