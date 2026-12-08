"""The dashboard page (NiceGUI). One page: a city map, the four-lane timeline, details and a table of events.

Everything it shows comes from the run logs (events.py reads them, svg.py draws them). It refreshes by itself once a second,
but only redraws when a log really changed or you clicked something.
"""
import json
import time
from typing import Any

from nicegui import ui

from ..models import Layout, Topology
from ..settings import DashboardCfg
from .events import Event, LogFollower, RunState, as_list, build_state, display_type, format_wall, node_status, sort_key, split_sessions, summarize
from .incremental import RunTracker
from .live import LiveFeed
from .nodes import HEX, glyph
from .style import BG, DIM, EDGE, FONT, FONT_FILES, FONT_NAME, HEADER_BG, PANEL_2, DOMAIN_COLORS, DOMAIN_NAMES, LANE_OF_TYPE, LANES, LINE, PANEL, TEXT, TRUST_COLORS, TRUST_NAMES
from .svg import Scene, city_scene, timeline_scene

TABLE_ROWS = 400
WINDOWS = {30: "Last 30 ticks", 60: "Last 60 ticks", 120: "Last 120 ticks", 0: "Whole run"}


class Hub:
    """Shared by every open browser tab: one reader of the logs, one cache of the computed state."""

    def __init__(self, cfg: DashboardCfg, topology: Topology, layout: Layout, sources: list[str] | None = None,
                 fingerprint: str | None = None, live: LiveFeed | None = None):
        self.cfg, self.topology, self.layout, self.fingerprint = cfg, topology, layout, fingerprint
        self.live = live                       # None = no live values (the page then only shows what the logs say)
        self.follower = LogFollower(sources if sources is not None else cfg.sources, int(cfg.max_initial_read_mb * 1_000_000))
        self.cutoffs = {"trusted": cfg.trusted_from, "degraded": cfg.degraded_from}
        self._cache: tuple[Any, ...] | None = None
        self._runs: list[str] = []
        self._latest: dict[str, tuple[str, int]] = {}   # run id -> newest (real time, tick), to put the newest run first
        self._trackers: dict[str, RunTracker] = {}      # runs with one Twin session: kept up to date event by event
        self._states: dict[str, RunState] = {}          # the CURRENT session of each run id (the newest Twin start)
        self._all_states: dict[str, RunState] = {}      # every session of the run id together (the old view)

    def poll(self) -> None:
        """Read new log lines and bring the state of the runs that got some up to date. Runs nothing happened in are left alone."""
        self.follower.poll()
        key = self.follower.version
        if self._cache == (key,):
            return
        self._cache = (key,)
        for run_id, fresh in self.follower.drain_new().items():
            self._update_run(run_id, fresh)
        self._runs = sorted(self._latest, key=lambda r: self._latest[r], reverse=True)

    def _update_run(self, run_id: str, fresh: list[Event]) -> None:
        fresh = sorted(fresh, key=sort_key)
        tracker = self._trackers.get(run_id)
        if tracker is not None and tracker.can_take(fresh):
            tracker.take(fresh)                             # fast path: the new events simply come after the old ones
            self._latest[run_id] = tracker.latest
            return
        # Slow path (first sight of a run, a restarted Twin, an event that arrived late): rebuild this run from all its events
        ev = sorted(self.follower.events_of(run_id), key=sort_key)
        self._trackers.pop(run_id, None)
        parts = split_sessions(ev)                          # a restarted Twin reuses the run id: its old events must not mix into the new session
        if len(parts) == 1 and RunTracker.eligible(parts[0]):
            tracker = RunTracker(self.topology, self.cutoffs, run_id, parts[0])
            self._trackers[run_id] = tracker
            now = every = tracker.state
        else:
            now = build_state(parts[-1], self.topology, self.cutoffs, run_id)
            every = now if len(parts) == 1 else build_state(ev, self.topology, self.cutoffs, run_id)
        now.sessions = every.sessions = len(parts)
        self._states[run_id], self._all_states[run_id] = now, every
        self._latest[run_id] = max((e.get("wall", ""), e["tick"]) for e in ev)

    def run_ids(self) -> list[str]:
        return self._runs

    def state(self, run_id: str | None, all_sessions: bool = False) -> RunState | None:
        """The state of a run. By default only its newest session (since the last Twin start); all_sessions=True gives every session."""
        return (self._all_states if all_sessions else self._states).get(run_id or (self._runs[0] if self._runs else ""))

    def skipped_note(self) -> str | None:
        """Said on the page when a huge log file was only read from its end, so nobody mistakes a cut history for a whole one."""
        if not self.follower.skipped:
            return None
        names = ", ".join(f"{p.name} ({n / 1e6:.0f} MB)" for p, n in list(self.follower.skipped.items())[:3])
        return (f"Big log file: the start was not read ({names}), so older events are missing. "
                f"Limit: dashboard.max_initial_read_mb = {self.cfg.max_initial_read_mb:g}.")

    def city_mismatch(self, st: RunState) -> str | None:
        """The map is drawn from OUR config. If the log came from a different city, say so instead of drawing a wrong map."""
        for e in st.events:
            d = e.get("data") if isinstance(e.get("data"), dict) else {}
            fp = d.get("city_fingerprint")
            if e["event_type"] == "scenario" and d.get("phase") == "run_started" and fp and self.fingerprint and fp != self.fingerprint:
                return f"This log came from another city (fingerprint {fp}, this map is {self.fingerprint}). Node positions may not match."
        return None


def _is_sample(st: RunState) -> bool:
    return any(isinstance(e.get("data"), dict) and e["data"].get("sample") for e in st.events)


def _has_stand_ins(st: RunState) -> bool:
    """True when a Guardian or Brain event was written by the Twin team's stand-ins (they mark every event stand_in)."""
    return any(isinstance(e.get("data"), dict) and e["data"].get("stand_in") for e in st.events)


CSS = f"""
body, .q-page, .nicegui-content {{ background:{BG} !important; color:{TEXT}; }}
{"".join(f"@font-face {{ font-family:'{FONT_NAME}'; font-weight:{w}; font-style:normal; font-display:swap; src:url('/tw-fonts/{f}') format('woff2'); }}" + chr(10) for w, f in FONT_FILES.items())}body, button, input, select, textarea, .q-btn, .q-field__native, .q-field__input, .q-field__control, .q-table, .q-table th, .q-table td, .q-menu, .q-item, .q-tooltip, .q-card, .q-toggle__label, .q-pagination, .font-mono, .q-btn-toggle {{ font-family:{FONT} !important; }}
.q-header {{ background:{HEADER_BG} !important; border-bottom:1px solid {LINE}; box-shadow:none !important; }}
.tw-sw {{ color:{TEXT}; font-size:14px; }}
.tw-sw .q-toggle__track {{ background:#1A1A1A !important; opacity:1 !important; border:1px solid #3A3A3A; }}
.tw-sw .q-toggle__thumb:after {{ background:#6E6E6E !important; box-shadow:none !important; }}
.tw-sw .q-toggle__inner--truthy .q-toggle__track {{ background:{EDGE} !important; border-color:{EDGE}; }}
.tw-sw .q-toggle__inner--truthy .q-toggle__thumb:after {{ background:#020202 !important; }}
.tw-sw .q-toggle__label {{ color:{DIM}; }}
.tw-sw .q-toggle__inner--truthy + .q-toggle__label {{ color:{TEXT}; }}
.tw-layer {{ color:{TEXT} !important; border-radius:6px; padding:0 10px; font-size:12px; letter-spacing:.03em; }}
.tw-layer.off {{ color:{DIM} !important; opacity:.6; }}
.tw-bar {{ height:60px; padding:0 22px; gap:18px; flex-wrap:nowrap; }}
.tw-brand-name {{ font-size:15px; font-weight:700; letter-spacing:.04em; line-height:1.1; color:{TEXT}; white-space:nowrap; }}
.tw-clock {{ display:flex; flex-direction:column; align-items:flex-end; gap:3px; min-width:96px; font-variant-numeric:tabular-nums; }}
.tw-clock-time {{ font-size:20px; font-weight:700; line-height:1; color:{TEXT}; }}
.tw-clock-sub {{ font-size:11px; letter-spacing:.06em; color:{DIM}; line-height:1; white-space:nowrap; }}
.tw-divider {{ width:1px; height:28px; background:{LINE}; }}
.tw-run .q-field__control {{ height:34px; min-height:34px; background:{PANEL_2}; border:1px solid {LINE}; border-radius:8px; padding:0 10px; }}
.tw-run .q-field__native, .tw-run .q-field__append {{ min-height:32px; font-size:13px; }}
.tw-run .q-field__control:before, .tw-run .q-field__control:after {{ display:none; }}
.tw-pill {{ display:inline-flex; align-items:center; gap:8px; height:28px; padding:0 12px; border-radius:999px; border:1px solid {LINE};
            background:{PANEL_2}; color:{DIM}; font-size:12px; letter-spacing:.04em; white-space:nowrap; }}
.tw-dot {{ width:8px; height:8px; border-radius:50%; background:{DIM}; }}
.tw-pill.live {{ color:{TEXT}; border-color:#1F5A45; }}
.tw-pill.live .tw-dot {{ background:#34D399; box-shadow:0 0 8px #34D399; animation:tw-pulse 1.6s ease-in-out infinite; }}
@keyframes tw-pulse {{ 0%,100% {{ opacity:1; }} 50% {{ opacity:.35; }} }}
.tw-sample {{ height:28px; padding:0 12px; border-radius:999px; border:1px solid #FBBF24; color:#FBBF24; font-size:11px; letter-spacing:.14em;
              display:inline-flex; align-items:center; white-space:nowrap; }}
.tw-stat {{ display:inline-flex; align-items:baseline; gap:6px; height:28px; padding:0 12px; border-radius:999px; border:1px solid {LINE};
            background:{PANEL_2}; white-space:nowrap; align-items:center; }}
.tw-stat-val {{ font-variant-numeric:tabular-nums; font-size:15px; font-weight:700; line-height:1; color:{TEXT}; }}
.tw-stat-val.bad {{ color:#FF5A5F; }}
.tw-stat-name {{ font-size:13px; line-height:1; color:{DIM}; }}
.q-card {{ background:{PANEL} !important; color:{TEXT}; border:1px solid {LINE}; box-shadow:none !important; border-radius:10px; }}
.text-dim {{ color:{DIM}; }}
.warnbar {{ background:#3A2A0B; color:#FBBF24; }}
.step {{ border:1px solid {LINE}; border-radius:999px; padding:2px 12px; font-size:13px; }}
.step-on {{ color:{TEXT}; }}
.step-off {{ color:{DIM}; opacity:.7; }}
.q-table__card, .q-table {{ background:transparent !important; color:{TEXT}; }}
"""


def field_glow(domains: list[str]) -> dict[str, str]:
    """CSS for a card that glows in the colour of its field (domain). A shared node has two fields: the left half glows in the first
    colour, the right half in the second. `!important` because the page's own card style switches shadows off."""
    cols = [DOMAIN_COLORS[d] for d in domains if d in DOMAIN_COLORS] or [EDGE]
    a, b = cols[0], cols[-1]
    if a == b:
        shadow = f"0 0 22px {a}66, 0 0 52px {a}33, inset 0 0 28px {a}1F"
    else:
        shadow = (f"-12px 0 26px -6px {a}99, 12px 0 26px -6px {b}99, 0 0 50px {a}22, "
                  f"inset 14px 0 26px -14px {a}44, inset -14px 0 26px -14px {b}44")
    return {"card": f"border:1px solid {a}; border-color:{a} {b} {b} {a}; box-shadow:{shadow} !important",
            "title": f"text-shadow:0 0 14px {a}"}


LEGEND_FONT = 16        # px. The legend is drawn at its natural size on any screen at least 1366 wide (it only shrinks if the column is narrower than the drawing)


def legend_svg() -> str:
    """The legend is drawn with the real node pictures, so it can never disagree with the map. Two rows, so it stays readable on a
    small screen: row 1 the four trust states, row 2 the two extras. Its width is set in pixels, because a card shrinks its children to their content and a percentage of that is tiny. It never grows past its natural size and shrinks only if the column is narrower."""
    rows = [[("Trusted", "trusted"), ("Degraded", "degraded"), ("Untrusted", "untrusted"), ("Isolated", "isolated")],
            [("Shared node (two colours)", "shared"), ("No verdict yet", "unknown")]]
    char_w = LEGEND_FONT * 0.62                                       # about the width of one character of Inter
    out, widest = [], 0.0
    for r, row in enumerate(rows):
        x, cy = 24.0, 24 + r * 44
        for label, st in row:
            if st == "shared":
                out.append(glyph(x + 16, cy, 32, ["power", "emergency"], "trusted", None, fill=PANEL))
            elif st == "unknown":
                out.append(glyph(x + 16, cy, 32, ["power"], "trusted", None, unknown=True, fill=PANEL))
            else:
                out.append(glyph(x + 16, cy, 32, ["power"], st, None, fill=PANEL))
            out.append(f'<text x="{x + 44:.0f}" y="{cy + 6}" font-size="{LEGEND_FONT}" fill="{TEXT}">{label}</text>')
            x += 44 + char_w * len(label) + 30
        widest = max(widest, x)
    w, h = round(widest), 24 + 44 + 24
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" preserveAspectRatio="xMinYMid meet" '
            f'style="display:block;width:{w}px;max-width:100%;height:auto" font-family="{FONT}">{"".join(out)}</svg>')


def _dot(color: str, ring: bool = False, dashed: bool = False) -> None:
    style = f"border:3px {'dashed' if dashed else 'solid'} {color};background:{BG}" if ring else f"background:{color}"
    ui.element("div").classes("w-3 h-3 rounded-full inline-block").style(style)


def build_page(hub: Hub) -> None:
    ui.dark_mode(True)
    ui.add_css(CSS)
    ui.colors(primary=EDGE, secondary="#9A9A9A", accent="#BDBDBD", dark=PANEL, info="#BDBDBD")   # page chrome = black, white, grey. Cyan belongs to Water only. (Quasar has a default blue "info" and a teal "secondary": set them too)
    S: dict[str, Any] = {"run": None, "node": None, "event": None, "window": hub.cfg.window_ticks, "follow": True, "end": None,
                         "edges": False, "attacks": True, "seen": None, "hidden": set(), "drag_since": None,
                         "labels": False, "system": False, "all": False}
    scenes: dict[str, Scene] = {}

    def state() -> RunState | None:
        return hub.state(S["run"], S["all"])

    # -------------------------------------------------------------- actions
    def pick(which: str, e: Any) -> None:
        scene = scenes.get(which)
        if not scene:
            return
        hit = scene.nearest(e.image_x, e.image_y, 50 if which == "city" else 30)
        if which == "city":
            S["node"] = hit if hit != S["node"] else None
        else:
            S["event"] = hit if hit != S["event"] else None
        redraw(force=True)

    def select_event(event_id: str) -> None:
        S["event"] = event_id
        redraw(force=True)

    DRAG_GUARD_SECONDS = 15.0                                                   # if the browser never says "released", stop waiting after this long

    def dragging() -> bool:
        t = S["drag_since"]
        if t is None:
            return False
        if time.monotonic() - t > DRAG_GUARD_SECONDS:
            S["drag_since"] = None
            return False
        return True

    def pan(e: Any) -> None:
        """The slider's own start/end-of-drag signal. While the knob is held the page must not rebuild, because a rebuild under a held knob is
        what left the page stuck on the slider."""
        phase = e.args[0] if isinstance(e.args, list) and e.args else e.args
        if phase == "start":
            S["drag_since"] = time.monotonic()
        else:
            S["drag_since"] = None
            redraw(force=True)

    def sync_slider(st: RunState) -> None:
        """The slider limits must be NUMBERS. `slider.props("max=30")` stores the TEXT '30', and the slider in the browser then
        crashes as soon as you touch it (it adds the limit to a number, and text + number glues instead of adding)."""
        if slider.props.get("min") != 0:
            slider.props["min"] = 0
        if slider.props.get("max") != max(st.tick, 1):                          # only touch the limits when they really moved
            slider.props["max"] = max(st.tick, 1)

    def follow_changed(on: bool) -> None:
        st = state()
        S["follow"], S["end"] = on, (None if on else (st.tick if st else 0))
        if not on and st:
            sync_slider(st)
            slider.set_value(st.tick)                                            # the knob starts at the end, where the timeline already is
        slider.set_visibility(not on)
        redraw(force=True)

    def slide(e: Any) -> None:
        """Runs when the slider is RELEASED ('change' event), not on every step of the drag: one redraw per release."""
        v = e.args[0] if isinstance(e.args, list) and e.args else e.args
        st = state()
        if S["follow"] or st is None or isinstance(v, bool) or not isinstance(v, (int, float)):
            return
        S["end"] = max(0, min(int(v), st.tick))
        redraw(force=True)

    def shown(st: RunState) -> RunState:
        """What the map and the node card show: the latest state, or the state as of the slider tick when Follow live is off."""
        if S["follow"] or S["end"] is None or S["end"] >= st.tick:
            return st
        return build_state([e for e in st.events if e["tick"] <= S["end"]], hub.topology, hub.cutoffs, st.run_id)

    layer_btns: dict[str, Any] = {}
    step_chips: list[Any] = []

    def style_layer(dom: str) -> None:
        """White text always (dim grey when the layer is off). The layer's colour stays on the outline and a faint fill."""
        on = dom not in S["hidden"]
        col = DOMAIN_COLORS[dom]
        if on:
            layer_btns[dom].classes(remove="off")
        else:
            layer_btns[dom].classes(add="off")
        layer_btns[dom].style(f"border:1px solid {col if on else LINE}; background:{col + '1A' if on else 'transparent'}")

    def toggle_layer(dom: str) -> None:
        S["hidden"] ^= {dom}
        style_layer(dom)
        redraw(force=True)

    # -------------------------------------------------------------- redraw
    def redraw(force: bool = False) -> None:
        if dragging():
            return                                                              # the release ('pan' end / 'change') redraws once
        hub.poll()
        ids = hub.run_ids()
        st = state()
        key = (hub.follower.version, S["run"], S["node"], S["event"], S["window"], S["follow"], S["end"], S["edges"], S["attacks"], frozenset(S["hidden"]),
               S["labels"], S["system"], S["all"])
        if not force and key == S["seen"]:
            return
        S["seen"] = key
        run_select.set_options(ids, value=(S["run"] if S["run"] in ids else (ids[0] if ids else None)))
        empty.set_visibility(st is None)
        body.set_visibility(st is not None)
        if st is None:
            warn.set_text("")
            warn.set_visibility(False)
            set_title(None)
            refresh_status()
            set_clock()
            set_stats(None)
            sessions_row.set_visibility(False)
            sample_chip.set_visibility(False)
            stand_in_chip.set_visibility(False)
            return
        mismatch = hub.city_mismatch(st) or hub.skipped_note()
        warn.set_text(mismatch or "")
        warn.set_visibility(bool(mismatch))
        sample_chip.set_visibility(_is_sample(st))
        stand_in_chip.set_visibility(_has_stand_ins(st))
        set_title(st)
        refresh_status()
        set_clock()
        set_stats(st)
        sessions_row.set_visibility(st.sessions > 1 or S["all"])
        older = st.sessions - 1
        sessions_note.set_text(f"{older} earlier session{'s' if older != 1 else ''} of this run id shown, ticks overlap" if S["all"] and older
                               else f"{older} earlier session{'s' if older != 1 else ''} hidden (the Twin was restarted)")
        running = len(st.attacks())
        attack_sw.set_text(f"Attacks · {running} running" if running else "Attacks · none running")
        per_lane = [0] * len(LANES)
        for e in st.events:
            k = LANE_OF_TYPE.get(e["event_type"])
            if k is not None:
                per_lane[k] += 1
        for i, chip in enumerate(step_chips):
            chip.set_text(f"{LANES[i]['title']} · {per_lane[i]}" + ("" if per_lane[i] else f"  (waiting for {LANES[i]['who']})"))
            chip.classes(replace="step " + ("step-on" if per_lane[i] else "step-off"))
        if not S["follow"]:
            sync_slider(st)
            S["end"] = min(S["end"] if S["end"] is not None else st.tick, st.tick)
        view = shown(st)
        map_note.set_text(f"Map as of tick {S['end']} (not live)" if view is not st else "")
        c = city_scene(hub.topology, hub.layout, view, selected=S["node"], show_edges=S["edges"], show_attacks=S["attacks"], hidden=set(S["hidden"]))
        t = timeline_scene(st, selected=S["event"], window_ticks=S["window"], end_tick=S["end"], labels=S["labels"], show_system=S["system"])
        scenes["city"], scenes["timeline"] = c, t
        city_img.set_content(c.content)
        timeline_img.set_content(t.content)
        rows = [{"id": e["event_id"], "time": (e.get("timestamp") or "")[11:19], "real": format_wall(e), "tick": e["tick"], "layer": e["layer"],
                 "type": display_type(e), "what": summarize(e)} for e in reversed(st.events[-TABLE_ROWS:])]
        table.rows = rows
        table.update()
        side.refresh()

    # -------------------------------------------------------------- side panels
    @ui.refreshable
    def side() -> None:
        st = state()
        if st is None:
            return
        live_values()
        if S["event"] and S["event"] in st.by_id:
            event_card(st, st.by_id[S["event"]])
        if S["node"]:
            node_card(shown(st), S["node"])
        attacks = st.attacks()
        with ui.card().classes("w-full"):
            ui.label("Scenarios").classes("text-lg font-bold")
            if not st.scenarios:
                ui.label("None started in this run.").classes("text-dim")
            for sc in st.scenarios:
                for f in sc["faults"]:
                    running = sc["scenario_id"] in {a["scenario_id"] for a in attacks}
                    with ui.row().classes("items-center gap-2"):
                        ui.icon("warning" if running else "check_circle", color="red" if running else "grey").classes("text-lg")
                        ui.label(f"{sc['name']} on {f['device_id']}" + (f" = {f['value']:g}" if f.get("value") is not None else "")
                                 + (" (running)" if running else " (stopped)" if sc["stopped"] else " (not started yet)")).classes("text-sm")
        incidents = [i for sc in st.scenarios for i in as_list(sc.get("incidents")) if isinstance(i, dict)]
        if incidents:
            running_incidents = {(r.get("scenario_id"), r.get("incident_id")) for r in st.incidents_running()}
            with ui.card().classes("w-full"):
                ui.label("Real incidents").classes("text-lg font-bold")
                for sc in st.scenarios:
                    for i in as_list(sc.get("incidents")):
                        if not isinstance(i, dict):
                            continue
                        is_running = (sc.get("scenario_id"), i.get("incident_id")) in running_incidents
                        if is_running:
                            how = "running"
                        elif sc.get("stopped"):
                            how = "stopped"
                        elif st.tick < i.get("start_tick", 0):
                            how = "not started yet"
                        else:
                            how = "over"
                        with ui.row().classes("items-center gap-2"):
                            ui.icon("warning" if is_running else "check_circle", color="red" if is_running else "grey").classes("text-lg")
                            ui.label(f"Real jam at {i.get('node_id')}, {len(as_list(i.get('affected_nodes')))} nodes affected, "
                                     f"ticks {i.get('start_tick')} to {i.get('end_tick')} ({how})").classes("text-sm")
        with ui.card().classes("w-full" + (" border-red-500" if st.escalations else "")):
            ui.label("Needs a person").classes("text-lg font-bold")
            if not st.escalations:
                ui.label("Nothing was escalated.").classes("text-dim")
            for e in st.escalations:
                d = e.get("data") if isinstance(e.get("data"), dict) else {}
                with ui.column().classes("gap-0 cursor-pointer").on("click", lambda _, i=e["event_id"]: select_event(i)):
                    ui.label(f"tick {e['tick']} · {d.get('reason') or d.get('incident') or 'human review'}").classes("text-sm").style("color:#FF5A5F")
        if st.failures:
            with ui.card().classes("w-full"):
                ui.label("Partner failures").classes("text-lg font-bold")
                for e in st.failures:
                    d = e.get("data") if isinstance(e.get("data"), dict) else {}
                    ui.label(f"tick {e['tick']} · {d.get('partner', '?')}: {d.get('failure', '?')}").classes("text-sm")
                    if d.get("handled"):
                        ui.label(f"handled: {d['handled']}").classes("text-xs text-dim")

    @ui.refreshable
    def live_values() -> None:
        """The newest sensor values from the Twin's feed: all of them (counts) or, with a node picked, that node's."""
        feed = hub.live
        if feed is None:
            return
        with ui.card().classes("w-full"):
            ui.label("Live values").classes("text-lg font-bold")
            text, live = feed.status()
            ui.label(text).classes("text-sm " + ("" if live else "text-dim")).mark("live-status")
            if S["node"] and feed.latest:
                rows = feed.node_values(S["node"])
                if not rows:
                    ui.label(f"No live values for {S['node']} yet.").classes("text-dim text-sm")
                for r in rows:
                    v = r["value"]
                    shown_value = "no value" if v is None else f"{v:g} {r['unit'] or ''}".strip()
                    with ui.row().classes("items-center gap-2"):
                        ui.label(r["device_id"] + (f" ({r['channel']})" if r.get("channel") else "")).classes("text-sm font-bold")
                        ui.label(shown_value).classes("text-sm").mark(f"live-{r['device_id']}")
                        ui.label(f"tick {r['tick']}").classes("text-xs text-dim")
            elif feed.latest:
                ui.label(f"{feed.count} readings per tick, run {feed.run_id}. Click a node to see its values.").classes("text-sm text-dim")

    def node_card(st: RunState, node_id: str) -> None:
        n = next((x for x in hub.topology.nodes if x.node_id == node_id), None)
        if n is None:
            return
        s = node_status(n, st)
        glow = field_glow(n.domains)
        with ui.card().classes("w-full").style(glow["card"]):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label(f"{n.node_id} · {n.label}").classes("text-lg font-bold").style(glow["title"])
                ui.button(icon="close", on_click=lambda: (S.update(node=None), redraw(force=True))).props("flat dense round")
            ui.label(f"{n.zone} · {', '.join(DOMAIN_NAMES.get(d, d) for d in n.domains)}" + (f" · {n.role.replace('_', ' ')}" if n.role != "standard" else "")).classes("text-dim text-sm")
            for sen in n.sensors:
                dv = st.devices.get(sen.device_id)
                with ui.row().classes("items-center gap-2"):
                    _dot(TRUST_COLORS[dv.trust] if dv else TRUST_COLORS["unknown"], ring=True)
                    ui.label(f"{sen.device_id}").classes("text-sm font-bold")
                    ui.label(f"{TRUST_NAMES[dv.trust] if dv else '?'}" + (f" ({dv.score:g})" if dv and dv.score is not None else "")
                             + (f", {dv.cut}" if dv and dv.cut else "") + (f", {dv.corrections} corrected" if dv and dv.corrections else "")).classes("text-sm")
            if n.actuators:
                ui.label("Actuators: " + ", ".join(n.actuators)).classes("text-sm")
            ui.label("Neighbours: " + (", ".join(n.neighbours) or "none")).classes("text-sm text-dim")
            mine = [e for e in st.events if _touches(e, n.node_id)][-6:]
            if mine:
                ui.label("Latest events").classes("text-sm font-bold mt-2")
                for e in reversed(mine):
                    ui.label(f"tick {e['tick']} · {e['layer']} · {summarize(e)}").classes("text-xs cursor-pointer").on("click", lambda _, i=e["event_id"]: select_event(i))

    def event_card(st: RunState, e: Event) -> None:
        with ui.card().classes("w-full border-l-4 border-white"):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label(f"{e['layer']} · {display_type(e)}").classes("text-lg font-bold")
                ui.button(icon="close", on_click=lambda: (S.update(event=None), redraw(force=True))).props("flat dense round")
            real = format_wall(e)
            ui.label(f"tick {e['tick']} · sim time {(e.get('timestamp') or '')[11:23]}" + (f" · real time {real}" if real else " · no real time in this event")).classes("text-dim text-sm")
            ui.label(summarize(e)).classes("text-sm")
            causes = st.causes.get(e["event_id"], [])
            if causes:
                ui.label("Came from: " + ", ".join(f"{st.by_id[c]['layer']} {st.by_id[c]['event_type']}" for c in causes if c in st.by_id)).classes("text-sm")
            ui.code(json.dumps(e.get("data"), indent=2, ensure_ascii=False)[:2500], language="json").classes("w-full text-xs")

    # -------------------------------------------------------------- header
    def set_title(st: RunState | None) -> None:
        """'Run 42-001 · seed 42': which run this page shows. The seed is only written when the log says it."""
        if st is None:
            title_label.set_text("No run yet")
            return
        short = st.run_id[4:] if st.run_id.startswith("run-") else st.run_id
        title_label.set_text(f"Run {short}" + (f" · seed {st.seed}" if st.seed is not None else ""))

    def refresh_status() -> None:
        """The ONE status chip. With the live feed it says what the feed says; without it, that the page only reads logs."""
        feed = hub.live
        text, live = feed.status() if feed is not None else ("Log only · no live feed", False)
        status_text.set_text(text)
        if live:
            status_pill.classes(add="live")
        else:
            status_pill.classes(remove="live")

    def set_clock() -> None:
        """The ONE clock. While the live feed is up it shows the feed's tick and simulated time. Otherwise the newest event of the log."""
        feed, st = hub.live, state()
        if feed is not None and feed.status()[1] and feed.tick is not None:
            tick, sim, src = feed.tick, feed.sim_time or "", "live"
        elif st is not None:
            tick, sim, src = st.tick, st.time, "from log"
        else:
            tick, sim, src = None, "", ""
        clock_time.set_text(sim[11:19] if len(sim) >= 19 else "-")
        clock_sub.set_text(f"tick {tick} · {src}" if tick is not None else "no clock yet")

    def set_stats(st: RunState | None) -> None:
        if st is None:
            vals = {"untrusted": "-", "cut": "-", "person": "-"}
        else:
            vals = {"untrusted": str(sum(1 for d in st.devices.values() if d.trust == "untrusted")),
                    "cut": str(sum(1 for d in st.devices.values() if d.cut)), "person": str(len(st.escalations))}
        for key, label in stat_vals.items():
            label.set_text(vals[key])
            bad = key in ("untrusted", "person") and vals[key] not in ("-", "0")
            if bad:
                label.classes(add="bad")
            else:
                label.classes(remove="bad")

    mark = ("<svg viewBox='0 0 48 48' width='34' height='34'><polygon points='" + " ".join(f"{x:g},{y:g}" for x, y in HEX)
            + f"' fill='none' stroke='{EDGE}' stroke-width='3' stroke-linejoin='round'/><circle cx='24' cy='24' r='4.5' fill='{EDGE}'/></svg>")
    stat_vals: dict[str, Any] = {}
    with ui.header().classes("items-center tw-bar"):
        ui.html(mark, sanitize=False).classes("flex items-center")
        title_label = ui.label("No run yet").classes("tw-brand-name").mark("run-title")
        ui.element("div").classes("tw-divider")
        run_select = ui.select([], on_change=lambda e: (S.update(run=e.value, node=None, event=None), redraw(force=True))) \
            .props("dense borderless dark options-dark").classes("w-44 tw-run")
        with ui.element("div").classes("tw-pill") as status_pill:
            ui.element("div").classes("tw-dot")
            status_text = ui.label("").mark("feed-status")
            ui.tooltip("Live sensor values come from the Twin's own feed. The map and timeline come from the run logs.")
        with ui.element("div").classes("tw-sample") as sample_chip:
            ui.label("SAMPLE DATA")
            ui.tooltip("The Twin events are real. The Guardian and Brain events are made up (each one is marked sample).")
        with ui.element("div").classes("tw-sample") as stand_in_chip:
            ui.label("STAND-IN LAYERS")
            ui.tooltip("The Guardian and Brain events come from the Twin team's stand-in scripts (mocks), not from the real "
                       "Guardian and Brain. The Twin events are real. Each stand-in event is marked stand_in.")
        ui.space()
        with ui.element("div").classes("tw-clock"):
            clock_time = ui.label("-").classes("tw-clock-time").mark("clock-time")
            clock_sub = ui.label("").classes("tw-clock-sub").mark("clock-tick")
        for key, title in (("untrusted", "Untrusted"), ("cut", "Cut off"), ("person", "Needs a person")):
            with ui.element("div").classes("tw-stat"):
                stat_vals[key] = ui.label("-").classes("tw-stat-val").mark(f"stat-{key}")
                ui.label(title).classes("tw-stat-name")

    warn = ui.label("").classes("w-full warnbar px-4 py-2 text-sm")
    empty = ui.column().classes("w-full items-center p-8")
    with empty:
        ui.icon("hourglass_empty", size="xl").classes("text-dim")
        ui.label("Waiting for a run").classes("text-xl")
        ui.label("The map and timeline fill in when something happens. A quiet Twin writes almost nothing, on purpose: normal readings are not logged.").classes("text-dim text-sm")
        ui.label("To see it work, start a scenario:").classes("text-dim text-sm")
        ui.code('python mocks/example_client.py --key $TWIN_KEY_SCENARIO --tool run_scenario --args \'{"name": "fake_reading"}\'', language="bash")
        ui.label("or look at made-up data with:  python -m twin.dashboard --sample").classes("text-dim text-sm")
        ui.label("Looking in: " + (", ".join(str(src) for src in hub.follower.sources) or "nowhere (no sources set)")).classes("text-dim text-xs")

    # -------------------------------------------------------------- body
    body = ui.column().classes("w-full gap-3 p-3")
    with body:
        with ui.row().classes("w-full no-wrap gap-3 items-start"):
            with ui.card().classes("w-2/3 p-2"):
                with ui.row().classes("w-full items-center gap-3 px-2"):
                    ui.label("City map").classes("text-lg font-bold")
                    with ui.row().classes("items-center gap-1"):
                        ui.label("Layers").classes("text-dim text-sm")
                        doms = [d for d in DOMAIN_COLORS if any(d in n.domains for n in hub.topology.nodes)]
                        for dom in doms:
                            layer_btns[dom] = ui.button(DOMAIN_NAMES[dom], on_click=lambda _, d=dom: toggle_layer(d)).props("flat dense no-caps size=sm").classes("tw-layer")
                            style_layer(dom)
                    ui.space()
                    with ui.switch("Connections", value=False, on_change=lambda e: (S.update(edges=e.value), redraw(force=True))).classes("tw-sw"):
                        ui.tooltip("Draw a line between every pair of neighbouring nodes. The lines of the selected node are always drawn.")
                    with ui.switch("Attacks", value=True, on_change=lambda e: (S.update(attacks=e.value), redraw(force=True))).classes("tw-sw") as attack_sw:
                        ui.tooltip("Show a pulsing red ring on every node that is being attacked right now. It only changes the drawing, nothing in the Twin.")
                map_note = ui.label("").classes("text-sm px-2")
                city_img = ui.interactive_image(size=(1920, 1080), content="", events=["click"], sanitize=False,
                                                on_mouse=lambda e: pick("city", e)).classes("w-full")
                ui.html(legend_svg(), sanitize=False).classes("w-full px-2")
                ui.label("Click a node for details. The shape of a node is its trust. A pulsing red ring with ! = an attack is running there. "
                         "Q = quarantined. Dimmer nodes: Guardian has not judged them yet.").classes("text-dim text-xs px-2")
            with ui.column().classes("w-1/3 gap-3"):
                side()

        with ui.card().classes("w-full p-2"):
            with ui.row().classes("w-full items-center gap-4 px-2"):
                ui.label("Timeline").classes("text-lg font-bold")
                with ui.row().classes("items-center gap-1"):
                    for i, lane in enumerate(LANES):
                        if i:
                            ui.label("→").classes("text-dim")
                        step_chips.append(ui.label(lane["title"]).classes("step step-off"))
                ui.select(WINDOWS, value=S["window"], on_change=lambda e: (S.update(window=e.value), redraw(force=True))).props("dense outlined dark options-dark").classes("w-40")
                with ui.switch("Labels", value=False, on_change=lambda e: (S.update(labels=e.value), redraw(force=True))).classes("tw-sw"):
                    ui.tooltip("Write a short text under every event. Off: only the selected event and its chain have text; hover any event to read it.")
                with ui.switch("System events", value=False, on_change=lambda e: (S.update(system=e.value), redraw(force=True))).classes("tw-sw"):
                    ui.tooltip("Show when the Twin started, a run started and a run ended. They are about the Twin itself, not the city.")
                ui.switch("Follow live", value=True, on_change=lambda e: follow_changed(e.value))
                slider = ui.slider(min=0, max=1, value=0).props("label").classes("w-64")
                slider.on("change", slide)
                slider.on("pan", pan)
                slider.set_visibility(False)
                ui.label("click an event to follow its chain").classes("text-dim text-sm")
            with ui.row().classes("w-full items-center gap-3 px-2") as sessions_row:
                sessions_note = ui.label("").classes("text-dim text-sm")
                with ui.switch("Show earlier sessions", value=False, on_change=lambda e: (S.update(all=e.value), redraw(force=True))).classes("tw-sw"):
                    ui.tooltip("A restarted Twin keeps the run id but counts ticks from 0 again. By default only the newest session is shown.")
            sessions_row.set_visibility(False)
            timeline_img = ui.interactive_image(size=(1800, 660), content="", events=["click"], sanitize=False,
                                                on_mouse=lambda e: pick("timeline", e)).classes("w-full")

        with ui.card().classes("w-full p-2"):
            ui.label("All events (newest first)").classes("text-lg font-bold px-2")
            columns = [{"name": "time", "label": "Sim time", "field": "time", "align": "left"},
                       {"name": "real", "label": "Real time", "field": "real", "align": "left"},
                       {"name": "tick", "label": "Tick", "field": "tick", "align": "right"},
                       {"name": "layer", "label": "Layer", "field": "layer", "align": "left"},
                       {"name": "type", "label": "Type", "field": "type", "align": "left"},
                       {"name": "what", "label": "What happened", "field": "what", "align": "left"}]
            table = ui.table(columns=columns, rows=[], row_key="id", pagination=15).props("dark flat dense").classes("w-full")
            table.on("rowClick", lambda e: select_event(e.args[1]["id"]))
    ui.label(("Map and timeline come from the run logs. Live values come from the Twin's feed. " if hub.live is not None else
              "Map and timeline come from the run logs (no live feed). ") +
             "Trust cut-offs are placeholders until Guardian publishes its own.").classes("text-xs text-dim px-4 pb-2")

    shown_feed: dict[str, Any] = {"version": None, "status": None}

    def refresh_live() -> None:
        """Twice a second: update the status chip and the clock, and redraw the values card only when a new tick arrived."""
        feed = hub.live
        refresh_status()
        set_clock()
        if feed is None:
            return
        text, _ = feed.status()
        if (feed.version, text) != (shown_feed["version"], shown_feed["status"]):
            shown_feed.update(version=feed.version, status=text)
            live_values.refresh()

    ui.timer(hub.cfg.refresh_seconds, redraw)
    ui.timer(0.5, refresh_live)
    refresh_live()
    redraw(force=True)


def _touches(e: Event, node_id: str) -> bool:
    d = e.get("data") if isinstance(e.get("data"), dict) else {}
    if d.get("node_id") == node_id or node_id in as_list(d.get("targets")):
        return True
    ids = [d.get("device_id")] + as_list(d.get("changed")) + [c.get("device_id") for c in as_list(d.get("corrections")) if isinstance(c, dict)]
    return any(isinstance(i, str) and i.split(".")[0] == node_id for i in ids)
