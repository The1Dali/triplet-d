"""A restarted timeline puts its last shown rows back on the screen (buffer.restore).

Live run 2026-12-03: the Brain restarted and the first jam (incident, commands, acks, effects)
vanished from the page; it was only in the log file.
"""

from __future__ import annotations

from src.common.log import EventLogger
from src.timeline.runlog import RunLog
from src.timeline.service import TimelineService

from .conftest import KEYS


def restart(h, cfg):
    h.s.close()
    return TimelineService(clock=h.clock, logger=EventLogger("test-timeline-2", None, "CRITICAL"),
                           timeline_cfg=cfg, hmac_keys=KEYS, runlog=RunLog(h.logdir, clock=h.clock))


def incident(h, iid="inc-0001", status="opened"):
    h.internal("brain/internal/incident", {"incident_id": iid, "type": "traffic_jam", "zone_id": "zone-01",
                                           "status": status, "confidence": 0.7, "severity": "high",
                                           "correlation_id": "twin-cid-1", "evidence": []})


def test_rows_come_back_after_a_restart(h, timeline_cfg):
    incident(h)
    incident(h, status="closed")
    before = [r["text"] for r in h.s.recent(0)]
    assert any("incident opened" in t for t in before)
    s2 = restart(h, timeline_cfg)
    assert s2.recent(0) == []                       # nothing until restore
    n = s2.restore()
    rows = s2.recent(0)
    assert n == len(before)
    assert [r["text"] for r in rows[:-1]] == before
    assert all(r.get("restored") for r in rows[:-1])
    assert "restored" in rows[-1]["text"] and rows[-1]["layer"] == "BRAIN"
    assert [r["seq"] for r in rows] == sorted({r["seq"] for r in rows})       # unique, increasing
    assert [r["text"] for r in s2.chain("twin-cid-1")] == [t for t, r in zip(before, h.s.recent(0)) if r.get("cid") == "twin-cid-1"]


def test_restore_can_be_turned_off(h, timeline_cfg):
    incident(h)
    cfg = {**timeline_cfg, "buffer": {**timeline_cfg["buffer"], "restore": {"enabled": False}}}
    s2 = restart(h, cfg)
    assert s2.restore() == 0 and s2.recent(0) == []


def test_nothing_to_restore(make, tmp_path, timeline_cfg):
    h = make()
    for f in h.logdir.glob("*.log"):
        f.unlink()
    s2 = restart(h, timeline_cfg)
    assert s2.restore() == 0


def test_retained_status_row_uses_receive_time(h):
    """A retained twin/status redelivered on reconnect carries its old time; its row must not."""
    old = h.clock.iso()
    h.clock.t += 600
    rows = h.twin("twin/status", {"status": "offline", "timestamp": old}, retained=True)
    assert rows and rows[-1]["ts"] == h.clock.iso()
