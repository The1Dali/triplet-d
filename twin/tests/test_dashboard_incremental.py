"""The dashboard keeps the state of a run up to date event by event (incremental.py) instead of rebuilding it.

The one promise that matters: whatever order the lines arrive in, the screen shows exactly what a full rebuild from every event
would show. Each test below feeds events to a real Hub in small chunks and, after every chunk, compares its state with the old
slow way (split_sessions + build_state on everything read so far).
"""
import json
import random
from datetime import datetime, timezone

import pytest

from twin.dashboard.events import LogFollower, build_state, sort_key, split_sessions
from twin.dashboard.incremental import RunTracker
from twin.dashboard.page import Hub
from twin.dashboard.svg import _parse, tick_clock
from twin.generator import generate
from twin.settings import DashboardCfg, load_config

CUT = {"trusted": 0.8, "degraded": 0.5}
RUN = "run-inc-001"
_n = 0


@pytest.fixture(scope="module")
def city():
    cfg = load_config()
    topo, layout = generate(cfg)
    return cfg, topo, layout


def ev(layer, tick, t, data=None, caused_by=None, wall_sec=None, wall=True, run=RUN, eid=None):
    """An event. `wall_sec` = seconds after 10:00:00 on the real clock (default: same as the tick)."""
    global _n
    _n += 1
    w = tick if wall_sec is None else wall_sec
    e = {"run_id": run, "event_id": eid or f"{layer}-{_n:06d}", "timestamp": f"2026-10-05T08:{tick // 60:02d}:{tick % 60:02d}.000Z",
         "tick": tick, "layer": layer, "event_type": t, "caused_by": caused_by or [], "data": data or {}}
    if wall:
        e["wall"] = f"2026-11-01T10:{w // 60:02d}:{w % 60:02d}.123Z"
    return e


def write(folder, events, name="part.jsonl", mode="a"):
    with open(folder / name, mode) as f:
        for e in events:
            f.write(json.dumps(e) + "\n")


def hub_for(city, folder):
    cfg, topo, layout = city
    return Hub(DashboardCfg(refresh_seconds=0.2, live_feed=False), topo, layout, sources=[str(folder)])


def story(city, run=RUN, start=0):
    """A realistic run: readings, verdicts that name them, a scenario, a quarantine, an action joined by token and key."""
    dev = city[1].nodes[0].sensors[0].device_id
    out = [ev("twin", start, "scenario", {"phase": "run_started", "seed": 7, "nodes": 4}, run=run)]
    for t in range(start + 1, start + 40):
        out.append(ev("twin", t, "reading", {"device_id": dev, "reading_id": f"{run}-r{t}", "value": 1.0 + t / 10, "unit": "cm"}, run=run))
        out.append(ev("guardian", t, "verdict", {"device_id": dev, "score": 0.9 if t % 9 else 0.3}, caused_by=[f"{run}-r{t}"], run=run))
    out.append(ev("twin", start + 10, "scenario", {"phase": "started", "scenario_id": "s1", "name": "flood",
                                                   "faults": [{"fault_id": "f1", "device_id": dev, "start_tick": start + 10}]}, run=run))
    out.append(ev("guardian", start + 12, "containment", {"tool": "quarantine_device", "status": "applied", "changed": [dev]}, run=run))
    out.append(ev("brain", start + 20, "decision", {"incident": "flood", "chosen_action": "close_valve", "idempotency_key": "k1"}, run=run))
    out.append(ev("guardian", start + 21, "verdict", {"score": 0.95, "token_id": "tok1", "approved_action": "close_valve"}, run=run))
    out.append(ev("twin", start + 22, "action", {"action": "close_valve", "targets": ["V1"], "status": "committed",
                                                 "token_id": "tok1", "idempotency_key": "k1"}, run=run))
    out.append(ev("brain", start + 25, "escalation", {"reason": "needs a person"}, run=run))
    out.append(ev("twin", start + 30, "scenario", {"phase": "stopped", "scenario_id": "s1", "faults": [{"fault_id": "f1", "end_tick": start + 30}]}, run=run))
    return sorted(out, key=sort_key)


def full(hub, events, run=RUN, all_sessions=False):
    """The old way: everything read so far, sessions split, one state built from scratch."""
    ev_sorted = sorted(events, key=sort_key)
    parts = split_sessions(ev_sorted)
    return build_state(ev_sorted if all_sessions else parts[-1], hub.topology, hub.cutoffs, run), len(parts)


def same(a, b):
    assert a.events == b.events
    assert a.by_id == b.by_id
    assert a.causes == b.causes
    assert (a.tick, a.time, a.seed) == (b.tick, b.time, b.seed)
    assert {k: vars(v) for k, v in a.devices.items()} == {k: vars(v) for k, v in b.devices.items()}
    assert a.scenarios == b.scenarios and a.escalations == b.escalations and a.failures == b.failures
    assert a.attacks() == b.attacks()
    assert a.incidents_running() == b.incidents_running()


# ---------------------------------------------------------------- incremental state equals the full rebuild
@pytest.mark.parametrize("chunk", [1, 3, 7, 50])
def test_state_after_every_chunk_equals_a_full_rebuild(city, tmp_path, chunk):
    hub, events, read = hub_for(city, tmp_path), story(city), []
    first_object = None
    for i in range(0, len(events), chunk):
        piece = events[i:i + chunk]
        write(tmp_path, piece)
        read += piece
        hub.poll()
        expected, parts = full(hub, read)
        same(hub.state(RUN), expected)
        assert hub.state(RUN).sessions == parts == 1
        first_object = first_object or hub.state(RUN)
        assert hub.state(RUN) is first_object                       # the same state object grew: nothing was rebuilt
    assert RUN in hub._trackers


def test_a_cause_that_only_resolves_later_gets_its_arrow_when_it_arrives(city, tmp_path):
    """An action logged BEFORE the Guardian event that carries its token id, and a verdict logged before its reading."""
    dev = city[1].nodes[0].sensors[0].device_id
    events = [ev("twin", 1, "scenario", {"phase": "run_started", "seed": 1}),
              ev("twin", 5, "action", {"action": "close_valve", "targets": ["V1"], "status": "committed", "token_id": "t9", "idempotency_key": "k9"}),
              ev("guardian", 6, "verdict", {"device_id": dev, "score": 0.9}, caused_by=["r-late"]),
              ev("guardian", 7, "verdict", {"score": 0.9, "token_id": "t9"}),
              ev("brain", 8, "decision", {"incident": "x", "idempotency_key": "k9"}),
              ev("twin", 9, "reading", {"device_id": dev, "reading_id": "r-late", "value": 1, "unit": "cm"})]
    hub, read = hub_for(city, tmp_path), []
    for e in events:
        write(tmp_path, [e])
        read.append(e)
        hub.poll()
        same(hub.state(RUN), full(hub, read)[0])
    st = hub.state(RUN)
    action = events[1]["event_id"]
    assert set(st.causes[action]) == {events[3]["event_id"], events[4]["event_id"]}      # joined by token id and by key
    assert st.causes[events[2]["event_id"]] == [events[5]["event_id"]]                    # the verdict now points at its reading


def test_an_event_that_arrives_late_falls_back_to_the_full_rebuild_and_stays_correct(city, tmp_path):
    hub, events = hub_for(city, tmp_path), story(city)
    early = [e for e in events if e["tick"] <= 20]
    write(tmp_path, early)
    hub.poll()
    late = ev("twin", 8, "reading", {"device_id": city[1].nodes[0].sensors[0].device_id, "reading_id": "late", "value": 5, "unit": "cm"})
    write(tmp_path, [late])
    hub.poll()
    same(hub.state(RUN), full(hub, early + [late])[0])
    rest = [e for e in events if e["tick"] > 20]
    write(tmp_path, rest)
    hub.poll()
    same(hub.state(RUN), full(hub, early + [late] + rest)[0])


def test_a_restarted_twin_starts_a_second_session_and_the_page_shows_the_new_one(city, tmp_path):
    hub, first = hub_for(city, tmp_path), story(city)
    write(tmp_path, first)
    hub.poll()
    assert hub.state(RUN).sessions == 1 and RUN in hub._trackers
    second = story(city, start=0)
    for e in second:                                              # the same run id, the clock starts over, later in real time
        e["wall"] = e["wall"].replace("T10:", "T11:")
        e["event_id"] += "-b"
    write(tmp_path, second)
    hub.poll()
    now, parts = full(hub, first + second)
    assert parts == 2 and hub.state(RUN).sessions == 2
    same(hub.state(RUN), now)
    same(hub.state(RUN, all_sessions=True), full(hub, first + second, all_sessions=True)[0])
    assert RUN not in hub._trackers                               # a run with two sessions always takes the full path


def test_only_the_run_that_got_new_lines_is_touched(city, tmp_path):
    hub = hub_for(city, tmp_path)
    a, b = story(city, run="run-A"), story(city, run="run-B")
    write(tmp_path, a, name="a.jsonl")
    write(tmp_path, b[:30], name="b.jsonl")
    hub.poll()
    state_a = hub.state("run-A")
    write(tmp_path, b[30:], name="b.jsonl")
    hub.poll()
    assert hub.state("run-A") is state_a                          # finished run: not rebuilt, not even re-sorted
    same(hub.state("run-B"), full(hub, b, run="run-B")[0])
    assert set(hub.run_ids()) == {"run-A", "run-B"}


def test_the_newest_run_comes_first(city, tmp_path):
    hub = hub_for(city, tmp_path)
    old, new = story(city, run="run-old"), story(city, run="run-new")
    for e in new:
        e["wall"] = e["wall"].replace("2026-11-01", "2026-11-02")
    write(tmp_path, new, name="n.jsonl")
    write(tmp_path, old, name="o.jsonl")
    hub.poll()
    assert hub.run_ids() == ["run-new", "run-old"]


def test_events_without_a_real_clock_time_still_work_through_the_full_path(city, tmp_path):
    hub, events = hub_for(city, tmp_path), story(city)
    for e in events[::5]:
        e.pop("wall")
    read = []
    for i in range(0, len(events), 20):
        write(tmp_path, events[i:i + 20])
        read += events[i:i + 20]
        hub.poll()
        same(hub.state(RUN), full(hub, read)[0])
    assert RUN not in hub._trackers


def test_a_repeated_event_id_never_takes_the_fast_path(city):
    topo = city[1]
    a, b = ev("twin", 1, "reading", {"reading_id": "x"}, eid="dup-1"), ev("guardian", 2, "verdict", {}, eid="dup-1")
    assert RunTracker.eligible([a, b]) is False
    assert RunTracker.eligible([a]) is True
    tracker = RunTracker(topo, CUT, RUN, [a])
    assert tracker.can_take([b]) is False                         # same id again: only the full rebuild can say what it means


def test_a_start_event_or_a_clock_that_fell_back_is_refused_by_the_tracker(city):
    topo = city[1]
    first = [ev("twin", t, "reading", {"reading_id": f"r{t}"}) for t in range(0, 40)]
    tracker = RunTracker(topo, CUT, RUN, first)
    assert tracker.can_take([ev("twin", 40, "reading", {})]) is True
    assert tracker.can_take([ev("twin", 41, "scenario", {"phase": "run_started"})]) is False      # a start may open a new session
    assert tracker.can_take([ev("twin", 3, "reading", {}, wall_sec=45)]) is False                  # the tick went far back


def test_random_chunks_of_a_big_run_always_agree_with_the_full_rebuild(city, tmp_path):
    rng = random.Random(5)
    hub, events, read = hub_for(city, tmp_path), story(city) * 1, []
    i = 0
    while i < len(events):
        n = rng.choice([1, 2, 5, 11])
        piece = events[i:i + n]
        i += n
        write(tmp_path, piece)
        read += piece
        hub.poll()
        same(hub.state(RUN), full(hub, read)[0])


# ---------------------------------------------------------------- the follower and the clock helper
def test_follower_hands_over_new_events_once_per_run(tmp_path):
    write(tmp_path, [ev("twin", 1, "reading", {}), ev("twin", 2, "reading", {}, run="other")])
    lf = LogFollower([str(tmp_path)])
    assert lf.poll() is True
    first = lf.drain_new()
    assert {r: len(v) for r, v in first.items()} == {RUN: 1, "other": 1}
    assert lf.drain_new() == {}
    write(tmp_path, [ev("twin", 3, "reading", {})])
    lf.poll()
    assert {r: len(v) for r, v in lf.drain_new().items()} == {RUN: 1}
    assert len(lf.events_of(RUN)) == 2 and lf.events_of("nope") == []


def _old_tick_clock(events):
    """The version before this change: it parsed the time of every event."""
    pts = [(e["tick"], _parse(e.get("timestamp", ""))) for e in events]
    pts = [(t, d) for t, d in pts if d]
    if len(pts) < 2 or pts[0][0] == pts[-1][0]:
        return lambda t: ""
    (t0, d0), (t1, d1) = pts[0], pts[-1]
    step = (d1 - d0) / (t1 - t0)
    return lambda t: (d0 + step * (t - t0)).strftime("%H:%M:%S")


def test_tick_clock_gives_the_same_answers_as_before():
    rng = random.Random(1)
    for _ in range(300):
        n = rng.randint(0, 8)
        events = []
        for k in range(n):
            ts = rng.choice(["", None, "garbage", f"2026-10-05T08:{rng.randint(0, 59):02d}:{rng.randint(0, 59):02d}.000Z"])
            e = {"tick": rng.choice([k, k, 5]) , "timestamp": ts}
            if ts is None:
                del e["timestamp"]
            events.append(e)
        old, new = _old_tick_clock(events), tick_clock(events)
        for t in (0, 3, 17):
            assert old(t) == new(t), events


# ---------------------------------------------------------------- gaps found by breaking the code on purpose
def test_an_arrow_to_an_event_id_that_is_logged_later_appears_when_that_event_arrives(city, tmp_path):
    target = ev("twin", 9, "reading", {"reading_id": "r-t", "value": 1, "unit": "cm"}, eid="tw-target")
    pointer = ev("guardian", 5, "verdict", {"score": 0.9}, caused_by=["tw-target"])
    hub = hub_for(city, tmp_path)
    write(tmp_path, [ev("twin", 1, "scenario", {"phase": "run_started", "seed": 1}), pointer])
    hub.poll()
    assert pointer["event_id"] not in hub.state(RUN).causes                # its target does not exist yet
    write(tmp_path, [target])
    hub.poll()
    assert hub.state(RUN).causes[pointer["event_id"]] == ["tw-target"]
    same(hub.state(RUN), full(hub, [pointer, target, hub.state(RUN).events[0]])[0])


def test_an_event_with_an_older_real_time_but_a_later_tick_can_split_a_session_so_the_full_path_decides(city, tmp_path):
    hub = hub_for(city, tmp_path)
    base = [ev("twin", t, "reading", {"reading_id": f"b{t}"}, wall_sec=t) for t in range(60, 101, 10)]
    odd = ev("twin", 120, "reading", {"reading_id": "odd"}, wall_sec=50)    # real time says: before tick 100, tick says: after
    write(tmp_path, base)
    hub.poll()
    write(tmp_path, [odd])
    hub.poll()
    expected, parts = full(hub, base + [odd])
    assert parts == 2                                                      # the full rebuild splits here, so the fast path must not take it
    assert hub.state(RUN).sessions == 2
    same(hub.state(RUN), expected)


def test_an_event_a_little_behind_in_tick_but_later_in_real_time_lands_in_its_place_not_at_the_end(city, tmp_path):
    hub = hub_for(city, tmp_path)
    base = [ev("twin", t, "reading", {"reading_id": f"b{t}"}, wall_sec=t) for t in range(60, 101, 10)]
    behind = ev("twin", 95, "reading", {"reading_id": "behind"}, wall_sec=500)
    write(tmp_path, base)
    hub.poll()
    write(tmp_path, [behind])
    hub.poll()
    same(hub.state(RUN), full(hub, base + [behind])[0])
    ticks = [e["tick"] for e in hub.state(RUN).events]
    assert ticks == sorted(ticks)


def test_a_run_that_grows_moves_to_the_front_of_the_run_list(city, tmp_path):
    hub = hub_for(city, tmp_path)
    write(tmp_path, [ev("twin", 1, "reading", {}, run="run-A", wall_sec=10)], name="a.jsonl")
    write(tmp_path, [ev("twin", 1, "reading", {}, run="run-B", wall_sec=20)], name="b.jsonl")
    hub.poll()
    assert hub.run_ids() == ["run-B", "run-A"]
    write(tmp_path, [ev("twin", 2, "reading", {}, run="run-A", wall_sec=30)], name="a.jsonl")
    hub.poll()
    assert hub.run_ids() == ["run-A", "run-B"]


# ---------------------------------------------------------------- huge files: only the end is read at start
def _lines(events):
    return [(json.dumps(e) + "\n").encode() for e in events]


def _ids(lf):
    return [e["event_id"] for e in sorted(lf.events_of(RUN), key=sort_key)]


def test_a_huge_file_is_read_from_its_end_and_a_half_line_is_never_counted_as_broken(tmp_path):
    events = [ev("twin", t, "reading", {"reading_id": f"r{t}"}, eid=f"e{t:03d}") for t in range(100)]
    write(tmp_path, events, name="big.jsonl")
    size = (tmp_path / "big.jsonl").stat().st_size
    lf = LogFollower([str(tmp_path)], max_initial_bytes=size // 3)
    assert lf.poll() is True
    got = _ids(lf)
    assert got and got[-1] == "e099" and len(got) < 100 and got == [f"e{t:03d}" for t in range(100 - len(got), 100)]
    assert lf.bad_lines == 0                                      # the cut line was thrown away quietly
    assert list(lf.skipped.values())[0] > 0
    write(tmp_path, [ev("twin", 200, "reading", {}, eid="e200")], name="big.jsonl")
    assert lf.poll() is True and _ids(lf)[-1] == "e200"           # lines that come later are read normally
    assert lf.bad_lines == 0


def test_a_line_that_starts_exactly_at_the_cut_is_kept(tmp_path):
    events = [ev("twin", t, "reading", {}, eid=f"e{t:03d}") for t in range(20)]
    write(tmp_path, events, name="big.jsonl")
    last_five = sum(len(x) for x in _lines(events[-5:]))
    lf = LogFollower([str(tmp_path)], max_initial_bytes=last_five)
    lf.poll()
    assert _ids(lf) == [f"e{t:03d}" for t in range(15, 20)]


def test_a_file_under_the_limit_or_without_a_limit_is_read_whole(tmp_path):
    events = [ev("twin", t, "reading", {}, eid=f"e{t:03d}") for t in range(30)]
    write(tmp_path, events, name="f.jsonl")
    for limit in (None, 0, 10_000_000):
        lf = LogFollower([str(tmp_path)], max_initial_bytes=limit)
        lf.poll()
        assert len(_ids(lf)) == 30 and lf.skipped == {}


def test_a_last_line_without_its_newline_yet_does_not_break_the_cut(tmp_path):
    events = [ev("twin", t, "reading", {}, eid=f"e{t:03d}") for t in range(10)]
    data = b"".join(_lines(events))
    (tmp_path / "f.jsonl").write_bytes(data[:-1])                 # the very last newline is not written yet
    lf = LogFollower([str(tmp_path)], max_initial_bytes=60)       # smaller than one line: the tail holds no newline at all
    lf.poll()
    assert lf.bad_lines == 0
    with open(tmp_path / "f.jsonl", "ab") as f:
        f.write(b"\n")
        f.write(_lines([ev("twin", 50, "reading", {}, eid="e050")])[0])
    lf.poll()
    assert "e050" in _ids(lf) and lf.bad_lines == 0


def test_the_hub_says_so_on_the_page_when_a_file_was_cut(city, tmp_path):
    events = [ev("twin", t, "reading", {}) for t in range(200)]
    write(tmp_path, events, name="big.jsonl")
    cfg, topo, layout = city
    small = Hub(DashboardCfg(live_feed=False, max_initial_read_mb=0.005), topo, layout, sources=[str(tmp_path)])
    small.poll()
    note = small.skipped_note()
    assert note and "big.jsonl" in note and "max_initial_read_mb" in note
    whole = Hub(DashboardCfg(live_feed=False), topo, layout, sources=[str(tmp_path)])
    whole.poll()
    assert whole.skipped_note() is None and len(whole.state(RUN).events) == 200


def test_the_default_limit_is_100_megabytes_and_zero_switches_it_off(city):
    assert load_config().dashboard.max_initial_read_mb == 100
    assert DashboardCfg(max_initial_read_mb=0).max_initial_read_mb == 0
    with pytest.raises(Exception):
        DashboardCfg(max_initial_read_mb=-1)


def test_a_big_file_that_is_replaced_by_a_small_one_loses_its_cut_note(tmp_path):
    events = [ev("twin", t, "reading", {}, eid=f"e{t:03d}") for t in range(100)]
    write(tmp_path, events, name="big.jsonl")
    size = (tmp_path / "big.jsonl").stat().st_size
    lf = LogFollower([str(tmp_path)], max_initial_bytes=size // 3)
    lf.poll()
    assert lf.skipped
    fresh = tmp_path / "fresh.tmp"
    fresh.write_bytes(b"".join(_lines([ev("twin", 300, "reading", {}, eid="n300")])))
    fresh.replace(tmp_path / "big.jsonl")                         # a new file under the old name, so a new inode
    lf.poll()
    assert lf.skipped == {} and "n300" in _ids(lf)
