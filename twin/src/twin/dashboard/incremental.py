"""Keeping the state of a run up to date WITHOUT rebuilding it from every event each time a line arrives.

Before this file, every new log line made the dashboard sort all events of all runs, split them into sessions, resolve who
caused what and walk every event again. That cost grows with the log, so past roughly 100,000 events one rebuild took longer
than the one second between two refreshes and the page froze.

RunTracker  holds the state of ONE run and folds new events into it. It only does so when the new events arrive exactly in the
            order a full rebuild would have put them, and when they cannot start a new session. Otherwise it says no
            (`can_take` is False) and the Hub does the full rebuild it always did, so the screen is never wrong, only slower
            on the rare day a restart or an out-of-order file shows up.
CauseIndex  the incremental twin of `resolve_causes` (events.py). It gives the same answer, including for links that only
            become resolvable when a LATER event arrives (a verdict logged before its reading, an action logged before the
            Guardian event that carries the same token id).
"""
from typing import Any

from ..models import Topology
from ..runlog import LAYER_ORDER
from .events import TICK_BACK, Event, RunState, _is_start, apply_event, new_run_state, sort_key, wall_time


class CauseIndex:
    def __init__(self) -> None:
        self.events: dict[str, Event] = {}                      # event_id -> event (ids must be unique, see RunTracker.ok)
        self.by_reading: dict[str, str] = {}                    # reading_id -> event id of the first reading that carries it
        self.by_token: dict[str, list[str]] = {}                # token_id -> ids of non-Twin events that carry it
        self.by_key: dict[str, list[str]] = {}                  # idempotency_key -> ids of non-Twin events that carry it
        self.actions_by_token: dict[str, list[str]] = {}        # token_id -> ids of Twin actions that carry it
        self.actions_by_key: dict[str, list[str]] = {}
        self.waiting: dict[str, set[str]] = {}                  # a text found in `caused_by` -> ids of events that name it
        self.causes: dict[str, list[str]] = {}                  # the answer, same shape as resolve_causes

    @staticmethod
    def _data(e: Event) -> dict[str, Any]:
        return e["data"] if isinstance(e.get("data"), dict) else {}

    def _causes_of(self, e: Event) -> list[str]:
        """The same rules as resolve_causes, for one event, against everything known so far."""
        found: list[str] = []
        for c in e.get("caused_by") or []:
            c = self.by_reading.get(c, c) if isinstance(c, str) else c
            if c in self.events and c != e["event_id"] and c not in found:
                found.append(c)
        d = self._data(e)
        if e["event_type"] == "action" and e["layer"] == "twin":
            for src in (self.by_token.get(d.get("token_id"), []) if isinstance(d.get("token_id"), str) else []) + \
                       (self.by_key.get(d.get("idempotency_key"), []) if isinstance(d.get("idempotency_key"), str) else []):
                if src not in found:
                    found.append(src)
        return found

    def add(self, e: Event) -> None:
        eid, d = e["event_id"], self._data(e)
        self.events[eid] = e
        for c in e.get("caused_by") or []:
            if isinstance(c, str):
                self.waiting.setdefault(c, set()).add(eid)
        is_reading_id = e["event_type"] == "reading" and isinstance(d.get("reading_id"), str)
        if is_reading_id:
            self.by_reading.setdefault(d["reading_id"], eid)
        tok = d.get("token_id") if isinstance(d.get("token_id"), str) else None
        key = d.get("idempotency_key") if isinstance(d.get("idempotency_key"), str) else None
        if e["layer"] != "twin":
            if tok:
                self.by_token.setdefault(tok, []).append(eid)
            if key:
                self.by_key.setdefault(key, []).append(eid)
        elif e["event_type"] == "action":
            if tok:
                self.actions_by_token.setdefault(tok, []).append(eid)
            if key:
                self.actions_by_key.setdefault(key, []).append(eid)
        # Which events can change because of this one: itself, those that named its id or its reading id, and Twin actions that
        # share its token id or idempotency key. Everything else keeps its answer.
        affected = {eid} | self.waiting.get(eid, set())
        if is_reading_id:
            affected |= self.waiting.get(d["reading_id"], set())
        if e["layer"] != "twin":
            affected |= set(self.actions_by_token.get(tok, [])) if tok else set()
            affected |= set(self.actions_by_key.get(key, [])) if key else set()
        for a in affected:
            found = self._causes_of(self.events[a])
            if found:
                self.causes[a] = found


class RunTracker:
    """The live state of one run that has had a single Twin session so far."""

    def __init__(self, topology: Topology, cutoffs: dict[str, float], run_id: str, events: list[Event]):
        """`events` must already be in display order and belong to one session."""
        self.cutoffs = cutoffs
        self.state: RunState = new_run_state(topology, run_id)
        self.index = CauseIndex()
        self.state.causes = self.index.causes
        self.ok = True                                  # False: never take the fast path (duplicate ids, or an event without real time)
        self.last_sort = None
        self.last_wall = None
        self.newest_tick = 0
        self.latest: tuple[str, int] = ("", 0)          # newest (real time text, tick), to order the run list
        for e in events:
            self._add(e)

    @staticmethod
    def eligible(events: list[Event]) -> bool:
        """The fast path needs a real-clock time on every event and ids that are unique inside the run."""
        return len({e["event_id"] for e in events}) == len(events) and all(wall_time(e) is not None for e in events)

    def _wall_key(self, e: Event):
        w = wall_time(e)
        return None if w is None else (w, e["tick"], LAYER_ORDER.get(e["layer"], 9), e["event_id"])

    def _add(self, e: Event) -> None:
        wk = self._wall_key(e)
        if wk is None or e["event_id"] in self.index.events:
            self.ok = False
        st = self.state
        st.events.append(e)
        st.by_id[e["event_id"]] = e
        self.index.add(e)
        apply_event(st, e, self.cutoffs)
        sk = sort_key(e)
        if self.last_sort is None or sk > self.last_sort:
            self.last_sort = sk
        if wk is not None and (self.last_wall is None or wk > self.last_wall):
            self.last_wall = wk
        self.newest_tick = max(self.newest_tick, e["tick"])
        self.latest = max(self.latest, (e.get("wall", ""), e["tick"]))

    def can_take(self, new: list[Event]) -> bool:
        """True when folding `new` (sorted in display order) into the state gives exactly what a full rebuild would."""
        if not self.ok:
            return False
        last_sort, last_wall, newest = self.last_sort, self.last_wall, self.newest_tick
        seen: set[str] = set()
        for e in new:
            if e["event_id"] in self.index.events or e["event_id"] in seen or _is_start(e):
                return False
            wk = self._wall_key(e)
            if wk is None or (last_wall is not None and wk < last_wall):
                return False                            # no real time, or older than something already shown: needs the full rebuild
            if e["tick"] < newest - TICK_BACK:
                return False                            # the clock fell back: a new session starts
            sk = sort_key(e)
            if last_sort is not None and sk < last_sort:
                return False
            seen.add(e["event_id"])
            last_sort, last_wall, newest = sk, wk, max(newest, e["tick"])
        return True

    def take(self, new: list[Event]) -> None:
        for e in new:
            self._add(e)
