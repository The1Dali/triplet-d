"""Bridge service: the Twin's MCP answers in, the Brain's MQTT messages out, and back for commands.

Like mocks/twin/service.py it knows nothing about MQTT or MCP transport: messages go out through
`publish(topic, payload, qos, retain)`, Twin calls go through an async `call(tool, args)` given to
`execute()`, and the clock is injected, so all of it is testable without a broker or a running Twin.

Out (as the Twin, sealed with twin-brain, + guardian when that key is set):
    twin/status, twin/meta, city/{zone}/sensor/{type}/{id}, city/{zone}/call, twin/actuator/{id}, twin/unit/{id}
In: brain/cmd/{target_id}
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from src.common import config
from src.common.envelope import EnvelopeError, parse_envelope, seal, seal_multi, verify_hmac
from src.common.ids import IdGenerator
from src.common.log import EventLogger, iso_utc

from .gate import GuardianGate, Post
from .mapping import CityMap, CommandError, TwinRequest
from .tokens import stand_in_token

Publisher = Callable[[str, str, int, bool], None]
TwinCall = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


class TwinCallError(Exception):
    """A Twin tool call failed (not reachable, tool error). `code` is the Twin's code when it gave one."""

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code


class BridgeService:
    def __init__(self, publish: Publisher, *, key: bytes, guardian_key: bytes | None = None,
                 cfg: dict[str, Any] | None = None, topics_cfg: dict[str, Any] | None = None,
                 clock: Callable[[], float] = time.time, logger: EventLogger | None = None):
        self.cfg = cfg or config.load("twin-bridge")
        self.topics = {k: v for k, v in (topics_cfg or config.load("topics"))["external_in"].items()
                       if v["source"] == "twin"}
        self._publish = publish
        self._key = key
        self._guardian_key = guardian_key
        self.clock = clock
        self.log = logger or EventLogger("twin-bridge")
        self._lock = threading.RLock()
        self.ids = IdGenerator(f"tb{int(clock())}")
        self.map: CityMap | None = None
        self.twin_run_id: str | None = None
        self.last_tick: int | None = None
        self.online = False
        self._last_call: dict[tuple[str, str], float] = {}      # (zone, category) -> time of the last Brain call
        self._busy_until: dict[str, float] = {}                 # unit id -> when it is free again
        self._cmd_prefix = self.cfg["mqtt"]["cmd_topic"].removesuffix("+")
        self.max_age = float(self.cfg["mqtt"]["max_command_age_s"])
        self.stats = {"readings": 0, "calls": 0, "commands": 0, "refused": 0, "skipped": 0}
        # What the bridge publishes besides the acks of the commands it carries (always on):
        #   publish_city      twin/meta (zones, sensors, the actuator and unit ids the command path accepts)
        #   publish_readings  readings, twin/status and its Last Will (whoever delivers the readings knows
        #                     whether the Twin is alive)
        #   publish_calls     emergency calls (city/{zone}/call); empty = follow publish_readings. Keep it on
        #                     when another publisher sends the readings but no calls (the Twin team's link).
        # `mode` is a shortcut: full = both on, commands_only = both off (another publisher, e.g. the Twin
        # team's Brain link, owns them). An explicit publish_city / publish_readings wins over the mode.
        self.mode = str(self.cfg.get("mode", "full"))
        if self.mode not in ("full", "commands_only"):
            raise ValueError(f"twin-bridge mode must be full or commands_only, got {self.mode!r}")
        default = self.mode == "full"
        self.publishes_city = _flag(self.cfg.get("publish_city"), default)
        self.publishes_readings = _flag(self.cfg.get("publish_readings"), default)
        self.publishes_calls = _flag(self.cfg.get("publish_calls"), self.publishes_readings)
        # Readings keep the Twin's reading id and their age (timestamps: keep_age), so a replayed or late
        # reading reaches the Brain as old as it really is and its input refuses it (E_STALE / E_REPLAY).
        self.timestamps = str(self.cfg.get("timestamps", "keep_age"))
        if self.timestamps not in ("keep_age", "twin", "relay"):
            raise ValueError(f"timestamps must be keep_age, twin or relay, got {self.timestamps!r}")
        self._offset_s = 0.0                                    # wall clock - Twin clock, per batch (keep_age)
        # Guardian gate (gate.py): ask the real Guardian before each command. Off by default; the bridge's runner
        # gives `guardian_post` (HTTP) when it is on.
        gcfg = self.cfg.get("guardian_gate") or {}
        self.gate: GuardianGate | None = None
        if _flag(gcfg.get("enabled"), False):
            self.gate = GuardianGate(gcfg, config.load("guardian-bridge"))
        self.guardian_post: Post | None = None

    # --- sealing and topics ---------------------------------------------------------------

    def _seal(self, body: dict[str, Any]) -> str:
        if self._guardian_key is None:
            return seal(body, self._key)
        return seal_multi(body, {"brain": self._key, "guardian": self._guardian_key})

    def _send(self, kind: str, body: dict[str, Any], retain: bool, **fields: str) -> None:
        route = self.topics[kind]
        self._publish(route["pattern"].format(**fields), self._seal(body), int(route["qos"]), retain)

    def _base(self, **extra: Any) -> dict[str, Any]:
        return {"id": self.ids.next(), "timestamp": iso_utc(self.clock()), "source": "twin", **extra}

    def status_payload(self, status: str) -> str:
        return self._seal(self._base(status=status))

    def status_topic(self) -> str:
        return self.topics["twin_status"]["pattern"]

    def subscriptions(self) -> list[tuple[str, int]]:
        return [(self.cfg["mqtt"]["cmd_topic"], 1)]

    # --- Twin state -------------------------------------------------------------------------

    def load_city(self, nodes: list[dict[str, Any]], actions: dict[str, Any], run_id: str | None) -> None:
        """Build the map from list_nodes + list_actions, then announce online + meta (retained)."""
        with self._lock:
            self.map = CityMap.build(nodes, actions, self.cfg)
            self.twin_run_id = run_id
            self.last_tick = None
            self.log.info("city_loaded", run_id=run_id, zones=len(self.map.zones), sensors=len(self.map.sensors),
                          actuators=len(self.map.actuators), units=len(self.map.units))
            self.announce()

    def announce(self) -> None:
        """twin/status online + twin/meta, after every MQTT (re)connect and every new Twin run."""
        with self._lock:
            if self.map is None:
                return
            self.online = True
            if self.publishes_readings:
                self._send("twin_status", self._base(status="online"), True)
            if not self.publishes_city:                   # the city (and its units) is announced by someone else
                return
            self._send("meta", self._base(**self.map.meta()), True)
            now = self.clock()
            for uid in self.map.units:                    # unit states (retained), so the Brain knows they are free
                self._unit_state(uid, "free" if self._busy_until.get(uid, 0) <= now else "en_route")

    def set_offline(self, reason: str) -> None:
        with self._lock:
            if self.online:
                self.online = False
                if self.publishes_readings:
                    self._send("twin_status", self._base(status="offline"), True)
                self.log.warning("twin_offline", reason=reason)

    # --- readings and calls --------------------------------------------------------------

    def relay_batch(self, batch: dict[str, Any]) -> int:
        """One get_readings answer -> Brain readings and calls. Returns the number of messages sent."""
        with self._lock:
            if self.map is None:
                return 0
            tick = int(batch["tick"])
            if batch.get("run_id") != self.twin_run_id or (self.last_tick is not None and tick < self.last_tick):
                # the Twin restarted: offline then online again makes the Brain reset its seq counters
                self.log.warning("twin_restart_seen", run_id=batch.get("run_id"), tick=tick, last_tick=self.last_tick)
                self.twin_run_id = batch.get("run_id")
                self.set_offline("twin restarted")
                self.announce()
                self.last_tick = None
            if self.last_tick is not None and tick == self.last_tick:
                return 0                                  # this tick was relayed already
            self.last_tick = tick
            if not (self.publishes_readings or self.publishes_calls):   # the poll only tracks the Twin's liveness
                self._free_units()
                return 0
            self._offset_s = self._clock_offset(batch)
            sent = 0
            for r in batch.get("readings", []):
                if self.publishes_readings:
                    sent += self._reading(r, tick)
                if self.publishes_calls:
                    sent += self._maybe_call(r, tick)
            self._free_units()
            return sent

    def _clock_offset(self, batch: dict[str, Any]) -> float:
        """Wall clock minus the Twin's clock at this batch (0 when the Twin runs on the live clock)."""
        t = _epoch(batch.get("time"))
        return self.clock() - t if t is not None else 0.0

    def _stamp(self, r: dict[str, Any]) -> str:
        """keep_age: the Twin's time moved onto the wall clock, so a reading 30 s old stays 30 s old.
        twin: the Twin's time as it is (only with clock.start: now). relay: the time we relay it (hides age)."""
        if self.timestamps == "twin":
            return r["timestamp"]
        t = _epoch(r.get("timestamp"))
        if self.timestamps == "relay" or t is None:
            return iso_utc(self.clock())
        return iso_utc(t + self._offset_s)

    def _reading(self, r: dict[str, Any], tick: int) -> int:
        relay = self.map.reading(r)
        if relay is None:
            return 0
        route = self.map.sensors[r["device_id"]]
        if not route.min <= relay.value <= route.max:     # the Brain would refuse it (E_RANGE): say so here
            self.stats["skipped"] += 1
            self.log.warning("reading_out_of_range", sensor_id=relay.sensor_id, value=relay.value,
                             min=route.min, max=route.max, twin_reading_id=r.get("reading_id"))
            return 0
        body = {"id": r.get("reading_id") or f"{self.ids.next()}-{relay.sensor_id}", "timestamp": self._stamp(r),
                "source": "twin",
                "sensor_id": relay.sensor_id, "zone_id": relay.zone_id, "type": relay.type, "value": relay.value,
                "unit": relay.unit, "origin": "simulated", "seq": int(r.get("tick", tick)),
                "twin_reading_id": r.get("reading_id"), "twin_time": r.get("timestamp")}
        self._send("reading", body, False, zone_id=relay.zone_id, type=relay.type, sensor_id=relay.sensor_id)
        self.stats["readings"] += 1
        return 1

    def _maybe_call(self, r: dict[str, Any], tick: int) -> int:
        rate = self.map.call_rate(r)
        if rate is None:
            return 0
        node, zone, category, value = rate
        ccfg = self.cfg["calls"]
        now = self.clock()
        if value < float(ccfg["min_rate"]) or now - self._last_call.get((zone, category), -1e18) < float(ccfg["repeat_s"]):
            return 0
        self._last_call[(zone, category)] = now
        text = ccfg["text"].format(rate=f"{value:g}", category=category, node=node,
                                   zone_name=self.map.zones[zone].get("name", zone))[:280]
        body = self._base(call_id=f"call-{zone}-{category}-{tick}", zone_id=zone,
                          category=category if category in ("fire", "accident", "flood", "medical") else "other",
                          text=text, twin_reading_id=r.get("reading_id"))
        self._send("call", body, False, zone_id=zone)
        self.stats["calls"] += 1
        self.log.info("call_relayed", zone_id=zone, category=category, rate=value, node=node)
        return 1

    # --- units ----------------------------------------------------------------------------

    def _unit_state(self, uid: str, status: str, **extra: Any) -> None:
        unit = self.map.units[uid]
        zone = extra.pop("zone_id", unit.home_zone)
        self._send("unit", self._base(unit_id=uid, status=status, zone_id=zone, **extra), True, unit_id=uid)

    def _free_units(self) -> None:
        now = self.clock()
        for uid, until in list(self._busy_until.items()):
            if until <= now:
                del self._busy_until[uid]
                self._unit_state(uid, "free")

    # --- commands -------------------------------------------------------------------------

    def handle(self, topic: str, payload: bytes | str, retained: bool = False) -> tuple[dict, TwinRequest] | None:
        """A brain/cmd message -> (command body, Twin request) to execute, or None (refused, acked here)."""
        if retained or not topic.startswith(self._cmd_prefix):
            return None
        with self._lock:
            try:
                env = parse_envelope(payload)
                verify_hmac(env, self._key, "twin")
                cmd = json.loads(env.body)
                if not isinstance(cmd, dict) or cmd.get("source") != "brain":
                    raise ValueError("command must be a JSON object from source brain")
                if not isinstance(cmd.get("id"), str) or not isinstance(cmd.get("action"), str):
                    raise ValueError("command needs string `id` and `action`")
                ts = datetime.fromisoformat(str(cmd["timestamp"]).replace("Z", "+00:00"))
                if ts.tzinfo is None or abs(ts.timestamp() - self.clock()) > self.max_age:
                    raise ValueError(f"command timestamp outside +-{self.max_age:g} s")
                target = topic.removeprefix(self._cmd_prefix)
                if cmd.get("target_id", target) != target:
                    raise ValueError(f"topic target {target!r} differs from body {cmd.get('target_id')!r}")
            except (EnvelopeError, ValueError, KeyError, TypeError) as e:
                self.stats["refused"] += 1
                self.log.warning("command_refused", topic=topic, reason=str(getattr(e, "detail", e)))
                return None                               # no trusted id to ack: like the mock Twin, only logged
            if self.map is None or not self.online:
                self.ack(cmd, "failed", reason="twin offline")
                return None
            if not self.map.is_target(target):
                self.stats["refused"] += 1
                self.log.warning("command_refused", topic=topic, reason=f"unknown target {target!r}")
                return None
            if target in self.map.units and self._busy_until.get(target, 0) > self.clock():
                self.ack(cmd, "rejected", reason="unit_busy")
                return None
            try:
                request = self.map.command(cmd)
            except CommandError as e:
                self.ack(cmd, "rejected", reason=e.reason)
                return None
            self.stats["commands"] += 1
            self.log.info("command_received", correlation_id=cmd["id"], target_id=target, action=cmd["action"],
                          twin_action=request.action, twin_targets=request.targets, twin_params=request.params)
            return cmd, request

    async def execute(self, call: TwinCall, cmd: dict[str, Any], req: TwinRequest) -> None:
        """[Guardian gate] -> preview (if the Twin requires it) -> stand-in token -> actuate, then ack. Never raises."""
        args = {"action": req.action, "targets": req.targets, "params": req.params}
        if self.gate is not None and not await self._gate(cmd):
            return
        try:
            if req.preview_required:
                preview = await call("preview_action", args)
                if not preview.get("would_pass_checks", True):
                    self.ack(cmd, "rejected", reason="preview: " + ",".join(preview.get("blocked_by") or ["blocked"]))
                    return
            token = None
            tcfg = self.cfg["guardian_token"]
            if tcfg["mode"] == "stand_in_unsigned":
                clock = await call("get_clock", {})
                token, _ = stand_in_token(clock, req.action, req.targets, req.params,
                                          float(tcfg["score"]), float(tcfg["lifetime_s"]))
            result = await call("actuate", {**args, "idempotency_key": cmd["id"], "token": token})
        except TwinCallError as e:
            self.log.error("actuate_failed", correlation_id=cmd["id"], error=str(e), code=e.code)
            self.ack(cmd, "rejected" if e.code else "failed", reason=e.code or str(e))
            return
        except Exception as e:                            # never lose a command silently
            self.log.error("actuate_failed", correlation_id=cmd["id"], error=repr(e))
            self.ack(cmd, "failed", reason=type(e).__name__)
            return
        if result.get("status") == "committed":
            self.ack(cmd, "done", twin_action_id=result.get("action_id"), replayed=result.get("replayed", False))
        else:
            self.ack(cmd, "rejected", reason=result.get("code") or "rejected", detail=result.get("message"))

    async def _gate(self, cmd: dict[str, Any]) -> bool:
        """Ask the Guardian. True: go on and carry the command out here. False: it is acked already."""
        if self.guardian_post is None or self.map is None:
            self.log.error("guardian_gate_unavailable", correlation_id=cmd["id"], target_id=cmd.get("target_id"))
            self.ack(cmd, "rejected", reason="guardian_gate: no Guardian connection")
            return False
        try:
            answer = await self.gate.ask(self.guardian_post, self.map, cmd)
        except Exception as e:                            # never lose a command silently
            self.log.error("guardian_gate_failed", correlation_id=cmd["id"], error=repr(e))
            self.ack(cmd, "rejected", reason=f"guardian_gate: {type(e).__name__}")
            return False
        self.log.info("guardian_decision", correlation_id=cmd["id"], target_id=cmd.get("target_id"),
                      action=cmd.get("action"), decision=answer.decision, reasons=answer.reasons,
                      trust_ref=answer.trust_ref, zone_id=(answer.call or {}).get("zone_id"))
        if answer.decision == "approved":
            return True
        if answer.decision == "forwarded":
            reply = answer.twin_reply or {}
            if reply.get("status") in ("ok", "committed"):
                self.ack(cmd, "done", via="guardian", warnings=",".join(answer.reasons) or None)
            else:
                self.ack(cmd, "rejected", reason="guardian forwarded, Twin: " + str(reply.get("status") or "no reply"))
            return False
        self.stats["guardian_blocked"] = self.stats.get("guardian_blocked", 0) + 1
        self.ack(cmd, "rejected", reason="guardian_blocked: " + ", ".join(answer.reasons))
        return False

    def ack(self, cmd: dict[str, Any], result: str, reason: str | None = None, **extra: Any) -> None:
        """twin/actuator/{id} or twin/unit/{id}, with correlation_id = the command id."""
        with self._lock:
            target, action = cmd.get("target_id"), cmd.get("action")
            fields: dict[str, Any] = {"correlation_id": cmd["id"], "result": result}
            if reason:
                fields["reason"] = str(reason)[:200]
            fields.update({k: v for k, v in extra.items() if v is not None})
            self.log.info("command_ack", correlation_id=cmd["id"], target_id=target, result=result, reason=reason)
            if self.map is not None and target in self.map.units:
                if result == "done":
                    self._busy_until[target] = self.clock() + float(self.cfg["units"]["busy_s"])
                    self._unit_state(target, "en_route", zone_id=(cmd.get("parameters") or {}).get("zone_id"), **fields)
                else:
                    unit = self.map.units[target]
                    self._send("unit", self._base(unit_id=target, zone_id=unit.home_zone, **fields), True,
                               unit_id=target)
                return
            if result == "done":
                fields["state"] = action
            self._send("actuator", self._base(actuator_id=target, **fields), True, actuator_id=target)


def _flag(value: Any, default: bool) -> bool:
    """A yes/no setting from YAML or an environment string; None = the default."""
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _epoch(text: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp() if text else None
    except ValueError:
        return None
