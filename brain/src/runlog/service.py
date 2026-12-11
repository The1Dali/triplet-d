"""Run-log writer core: the Brain's internal messages -> events in the Twin's run-log format.

No broker and no Twin here (testable as is): __main__ feeds it brain/internal/{incident,decision,outcome} and gives
each event the Twin's clock (get_clock: run_id, tick, time) when it writes it.

    outcome `sent`     -> decision   {incident, chosen_action, idempotency_key = the command id (the Twin's action
                                      event carries the same key: the dashboard joins them), origin, reason, ...}
    outcome `refused`  -> decision   {incident, chosen_action: null, reason: "<rule>: <detail>"}
                          + escalation when the rule is in escalate_rules (the Guardian's verdict, a quarantine)
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.common import config
from src.common.log import EventLogger

Event = tuple[str, dict[str, Any]]                 # (event_type, data)


def _wall() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class RunLog:
    def __init__(self, cfg: dict[str, Any] | None = None, logger: EventLogger | None = None):
        self.cfg = cfg or config.load("runlog")
        self.dir = config.resolve(self.cfg.get("dir", "run-logs"))
        self.escalate = set(self.cfg.get("escalate_rules", ["S1", "S2", "S8"]))
        lcfg = self.cfg.get("logging", {})
        self.log = logger or EventLogger("brain-runlog", lcfg.get("file"))
        self.incidents: dict[str, str] = {}        # incident_id -> "traffic_jam in industrial"
        self.decisions: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        # event ids unique to this writer's start (as the Brain's command ids): the Twin's dashboard keeps ONE event per
        # (layer, event_id), and another file with `brain-000001` (e.g. the Twin team's stand-in Brain in
        # twin/run-logs/) would hide ours (live run 2026-12-10)
        n, digits, out = int(time.time()), "0123456789abcdefghijklmnopqrstuvwxyz", ""
        while n:
            n, r = divmod(n, 36)
            out = digits[r] + out
        self.session = out or "0"

    # --- inputs -------------------------------------------------------------------------

    def on_incident(self, msg: dict[str, Any]) -> None:
        iid = msg.get("incident_id")
        if iid:
            self.incidents[iid] = f"{msg.get('type', 'incident').replace('_', ' ')} in {msg.get('zone_id', '?')} ({iid})"

    def on_decision(self, msg: dict[str, Any]) -> None:
        if msg.get("id"):
            self.decisions[msg["id"]] = msg
            if len(self.decisions) > 500:              # keep the newest only
                for k in list(self.decisions)[:100]:
                    del self.decisions[k]

    def on_outcome(self, msg: dict[str, Any]) -> list[Event]:
        status = msg.get("status")
        if status not in ("sent", "refused"):
            return []                                  # acks and failures: the Twin logs its own `action` event
        iid = msg.get("incident_id", "")
        d = self.decisions.get(msg.get("decision_id", ""), {})
        base = {"incident": self.incidents.get(iid, iid), "incident_id": iid, "decision_id": msg.get("decision_id"),
                "origin": d.get("origin"), "reading_ids": [msg["correlation_id"]] if msg.get("correlation_id") else []}
        if status == "sent":
            data = {**base, "chosen_action": f"{msg.get('action')} {msg.get('target_id')}",
                    "idempotency_key": msg.get("command_id"), "reason": (d.get("explanation") or "")[:200]}
            return [("decision", data)]
        reason = f"{msg.get('rule')}: {msg.get('detail') or ''}".strip()[:200]
        out: list[Event] = [("decision", {**base, "chosen_action": None, "refused": f"{msg.get('action')} {msg.get('target_id')}",
                                          "reason": reason})]
        if msg.get("rule") in self.escalate:
            out.append(("escalation", {"incident": base["incident"], "incident_id": iid,
                                       "reason": f"{reason}. A person must check: {base['incident']}."[:300]}))
        return out

    # --- output -------------------------------------------------------------------------

    def write(self, stamp: dict[str, Any], event_type: str, data: dict[str, Any], caused_by: list[str] | None = None) -> str:
        """`stamp` is the Twin's get_clock answer (run_id, tick, time). Returns the new event_id."""
        with self._lock:
            path = self.dir / f"{stamp['run_id']}.brain.jsonl"
            self.dir.mkdir(parents=True, exist_ok=True)
            number = (sum(1 for _ in open(path, encoding="utf-8")) if path.exists() else 0) + 1   # a restart continues
            event_id = f"brain-{self.session}-{number:06d}"
            line = {"run_id": stamp["run_id"], "event_id": event_id, "timestamp": stamp.get("time"),
                    "tick": stamp.get("tick"), "wall": _wall(), "layer": "brain", "event_type": event_type,
                    "caused_by": caused_by or [], "data": {k: v for k, v in data.items() if v is not None}}
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(line, separators=(",", ":"), ensure_ascii=False) + "\n")
            return event_id

    def write_events(self, stamp: dict[str, Any], events: list[Event]) -> list[str]:
        """Write one outcome's events with their causes, so the Twin's dashboard draws the arrows:
        a decision points at the readings behind it (the dashboard accepts a reading_id in `caused_by` and finds the
        Twin's reading event itself), and an escalation points at the refused decision written just before it."""
        ids: list[str] = []
        last_decision: str | None = None
        for event_type, data in events:
            if event_type == "decision":
                caused_by = [r for r in data.get("reading_ids") or [] if isinstance(r, str)]
            elif event_type == "escalation" and last_decision:
                caused_by = [last_decision]
            else:
                caused_by = []
            eid = self.write(stamp, event_type, data, caused_by)
            if event_type == "decision":
                last_decision = eid
            ids.append(eid)
        return ids

    def handle(self, topic_kind: str, msg: dict[str, Any]) -> list[Event]:
        if topic_kind == "incident":
            self.on_incident(msg)
        elif topic_kind == "decision":
            self.on_decision(msg)
        elif topic_kind == "outcome":
            return self.on_outcome(msg)
        return []


def parse(payload: bytes | str) -> dict[str, Any] | None:
    try:
        doc = json.loads(payload)
    except (ValueError, TypeError):
        return None
    if isinstance(doc, dict) and "body" in doc and isinstance(doc["body"], str):   # a sealed envelope
        try:
            doc = json.loads(doc["body"])
        except ValueError:
            return None
    return doc if isinstance(doc, dict) else None
