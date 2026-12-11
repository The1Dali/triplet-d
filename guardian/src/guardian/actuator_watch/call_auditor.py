"""Audit Brain actuator calls and enforce trust, policy, safety, rate and capability checks."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta

from pydantic import ValidationError

from guardian.actuator_watch.effect_verifier import EffectVerifier
from guardian.adapters.schemas import ActuatorCallIn, TwinReply
from guardian.adapters.twin_client import TwinClient, TwinUnavailable
from guardian.adapters.twin_names import TwinNameAdapter, TwinNameError
from guardian.audit.logger import AuditLogger
from guardian.clock import Clock
from guardian.config import CityModel, Crosschecks, Policies, TwinNames
from guardian.containment.manager import ContainmentManager
from guardian.detectors.semantic_plausibility import SemanticDetector
from guardian.ingest.state_store import StateStore
from guardian.models import ActuatorCall, Decision, Status
from guardian.threat.correlator import Correlator


class CallAuditor:
    def __init__(self, policies: Policies, city: CityModel, cc: Crosschecks, state: StateStore,
                 containment: ContainmentManager, semantic: SemanticDetector, twin: TwinClient,
                 verifier: EffectVerifier, correlator: Correlator, audit: AuditLogger, clock: Clock,
                 twin_names: TwinNames | None = None) -> None:
        self.p, self.city, self.cc, self.state = policies, city, cc, state
        self.containment, self.semantic, self.twin = containment, semantic, twin
        self.verifier, self.correlator, self.audit, self.clock = verifier, correlator, audit, clock
        self.twin_names = TwinNameAdapter(twin_names) if twin_names is not None else None
        self.calls: deque[tuple[datetime, str, str]] = deque(maxlen=10_000)  # ts, caller, actuator
        # dispatch keys, see _dispatch_key
        self.dispatched: set[str] = set(state.db.get_kv("dispatched_units", []))

    def _authorise(self, call: ActuatorCall, zone: str | None, expected_sensor_id: str | None = None,
                   require_exact_zone: bool = False) -> list[str]:
        if not call.trust_ref:
            return ["trust_ref_missing"]
        v = self.state.get_verdict(call.trust_ref)
        if v is None:
            return ["trust_ref_unknown"]
        out = []
        if expected_sensor_id and v.sensor_id != expected_sensor_id:
            out.append("trust_ref_sensor_mismatch")
        if v.status != Status.trusted:
            out.append("trust_ref_not_trusted")
        if v.expires_at < self.clock.now():
            out.append("trust_ref_expired")
        reason = self.containment.contained_reason(v.sensor_id)
        if reason:
            out.append(reason)
        zone_mismatch = v.zone_id != zone if require_exact_zone else bool(
            v.zone_id and v.zone_id != zone and v.zone_id not in self.cc.adjacency.get(zone or "", [])
        )
        if zone and zone_mismatch:
            out.append("trust_ref_zone_mismatch")
        return out

    def _dispatch_key(self, call: ActuatorCall) -> str:
        """What makes two dispatches the same (policies.safety.duplicate_dispatch_per):
        call (default): incident, station, unit type, mode, zone and target all match, so a repeated call is
          refused but a perimeter's further units (other zones, mode contain) and other unit types are not;
        unit_type: one unit of each type per incident; incident: one unit per incident."""
        p, per = call.params, self.p.safety.duplicate_dispatch_per
        if per == "incident":
            return str(call.incident_id)
        if per == "unit_type":
            return f"{call.incident_id}|{p.get('unit_type', '')}"
        parts = (call.incident_id, p.get("station_id") or call.actuator_id, p.get("unit_type"),
                 p.get("mode"), call.zone_id or p.get("zone_id"), p.get("target_id"))
        return "|".join(str(v or "") for v in parts)

    def _policy(self, call: ActuatorCall, zone: str | None, caller: str) -> list[str]:
        out = []
        z = self.city.zones.get(zone or "")
        if (call.action == "set_grid_state" and call.params.get("state") == "disconnected" and z and z.hospital
                and self.p.safety.no_grid_disconnect_in_hospital_zone):
            out.append("safety_hospital_grid")
        if call.action == "dispatch_unit" and self.p.safety.no_duplicate_dispatch:
            if not call.incident_id:
                out.append("incident_id_missing")
            elif self._dispatch_key(call) in self.dispatched:
                out.append("duplicate_dispatch")
        cap = self.semantic.action_capability(call, zone)
        if cap:
            out.append(cap)
        now = self.clock.now()
        minute = now - timedelta(seconds=60)
        by_caller = sum(1 for t, c, _ in self.calls if c == caller and t > minute)
        by_act = sum(1 for t, _, a in self.calls if a == call.actuator_id and t > minute)
        if by_caller >= self.p.rate_limits.per_caller_per_min or by_act >= self.p.rate_limits.per_actuator_per_min:
            out.append("rate_limited")
        return out

    async def handle(self, call: ActuatorCall, caller: str) -> Decision:
        now = self.clock.now()
        original_call = call
        approval_only = False
        expected_sensor_id: str | None = None
        expected_zone_id: str | None = None
        alias_actions = {"normal", "priority", "open", "close", "shed", "dispatch"}
        is_twin_alias = caller == "brain" and (
            call.action in alias_actions or call.actuator_id.startswith("unit-")
            or call.actuator_id.rsplit("-", 1)[-1] in (self.twin_names.names.actuators if self.twin_names else {})
        )
        if is_twin_alias:
            approval_only = True
            try:
                if self.twin_names is None:
                    raise TwinNameError("Twin name adapter is not configured")
                if call.actuator_id.startswith("unit-"):
                    if not call.incident_id:
                        raise TwinNameError("dispatch requires incident_id")
                    unit_type, destination_zone = self.twin_names.unit_request(
                        call.actuator_id, call.action, {**call.params, "zone_id": call.params.get("zone_id", call.zone_id)}
                    )
                    if call.zone_id and call.zone_id != destination_zone:
                        raise TwinNameError("dispatch zone_id must match params.zone_id")
                    call = call.model_copy(update={
                        "action": "dispatch_unit", "zone_id": destination_zone,
                        "params": {"unit_type": unit_type, "zone_id": destination_zone},
                    })
                else:
                    request = self.twin_names.actuator_request(call.actuator_id, call.action, call.params)
                    expected_sensor_id = request.guardian_sensor_id
                    expected_zone_id = request.guardian_zone_id
                    call = call.model_copy(update={"action": request.guardian_action, "params": request.guardian_params})
            except TwinNameError as exc:
                message = str(exc)
                if "unknown Twin actuator" in message or "unknown dispatch unit" in message:
                    reason = "unknown_actuator"
                elif "requires incident_id" in message:
                    reason = "incident_id_missing"
                elif "zone_id must match" in message:
                    reason = "actuator_zone_mismatch"
                else:
                    reason = "schema_invalid"
                decision = Decision(call_id=original_call.call_id, decision="blocked", reasons=[reason])
                self.audit.emit("decision", f"blocked {original_call.action} {original_call.actuator_id} ({reason})",
                                actuator_id=original_call.actuator_id, zone_id=original_call.zone_id,
                                data={"kind": "actuator_call", "caller": caller, "call": original_call.model_dump(),
                                      "decision": decision.decision, "reasons": decision.reasons,
                                      "detail": str(exc)[:300]})
                responses = self.correlator.observe_decision(caller, original_call.actuator_id,
                                                              original_call.zone_id, decision.reasons,
                                                              original_call.call_id)
                await self.correlator.execute(responses)
                return decision

        actuator = self.p.actuators.get(call.actuator_id)
        alias_sensor = self.state.get(expected_sensor_id) if expected_sensor_id else None
        alias_zone = alias_sensor.zone_id if alias_sensor else None
        zone = expected_zone_id or ((actuator.zone_id if actuator else None) or alias_zone or call.zone_id)
        reasons: list[str] = []
        warnings: list[str] = []
        if self.containment.is_quarantined(caller):
            reasons.append("caller_quarantined")
        if call.action in self.p.containment_actions:
            reasons.append("containment_reserved")  # only the Guardian itself issues containment
        if approval_only and expected_sensor_id and alias_sensor is None:
            reasons.append("sensor_not_found")
        elif actuator is None and not approval_only:
            reasons.append("unknown_actuator")
        if approval_only and expected_sensor_id and call.zone_id != expected_zone_id:
            reasons.append("actuator_zone_mismatch")
        if approval_only and expected_sensor_id and alias_sensor is not None and alias_sensor.zone_id != expected_zone_id:
            reasons.append("actuator_zone_mismatch")
        if approval_only and not expected_sensor_id and call.zone_id not in self.city.zones:
            reasons.append("unknown_zone")
        reasons += self._authorise(call, zone, expected_sensor_id, require_exact_zone=approval_only)
        if self.containment.is_quarantined(call.actuator_id):
            reasons.append("device_quarantined")
        if self.containment.is_unreliable(call.actuator_id):
            reasons.append("actuator_unreliable")
        reasons += self._policy(call, zone, caller)
        hour = (now + timedelta(hours=self.city.timezone_offset_h)).hour
        if hour in self.p.odd_hours.hours and call.action in self.p.odd_hours.actions:
            warnings.append("odd_hour_action")
        self.calls.append((now, caller, call.actuator_id))
        reasons = list(dict.fromkeys(reasons))

        reply: dict[str, object] | None = None
        if approval_only and not reasons:
            if call.action == "dispatch_unit" and self.p.safety.no_duplicate_dispatch:
                self.dispatched.add(self._dispatch_key(call))
                self.state.db.put_kv("dispatched_units", sorted(self.dispatched))
        elif not approval_only and not reasons:
            try:
                raw = await self.twin.call_tool(call.action, ActuatorCallIn.from_call(call).model_dump())
                reply = TwinReply.model_validate(raw).model_dump()
            except (TwinUnavailable, ValidationError) as e:
                reasons.append("twin_unreachable")
                self.audit.emit("error", f"twin call {call.call_id} failed: {e}"[:300], actuator_id=call.actuator_id,
                                zone_id=zone, data={"kind": "twin_unreachable"})
        if reply is not None:
            if reply.get("status") == "rejected":
                warnings.append("twin_rejected")
            else:
                if call.action == "dispatch_unit" and call.incident_id:
                    self.dispatched.add(self._dispatch_key(call))
                    self.state.db.put_kv("dispatched_units", sorted(self.dispatched))
                warnings += await self.verifier.expect(call, reply)
        decision = Decision(call_id=call.call_id,
                            decision="blocked" if reasons else "approved" if approval_only else "forwarded",
                            reasons=reasons + warnings, twin_reply=reply)
        self.audit.emit(
            "decision", f"{decision.decision} {call.action} {call.actuator_id}"
                        + (f" ({', '.join(decision.reasons)})" if decision.reasons else ""),
            actuator_id=call.actuator_id, zone_id=zone,
            data={"kind": "actuator_call", "caller": caller, "call": original_call.model_dump(),
                  "justification": call.justification, "decision": decision.decision,
                  "reasons": decision.reasons, "twin_reply": reply})
        responses = self.correlator.observe_decision(caller, call.actuator_id, zone, decision.reasons, call.call_id)
        await self.correlator.execute(responses)
        return decision
