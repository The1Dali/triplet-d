"""src/runlog: the Brain's part of the Twin's run log, in the Twin's format (twin/src/twin/runlog.py)."""

from __future__ import annotations

import argparse
import json

import pytest

from src.common import config
from src.common.log import EventLogger
from src.runlog.service import RunLog, parse

STAMP = {"run_id": "run-42-001", "tick": 312, "time": "2026-12-10T09:30:49.000Z"}
TWIN_KEYS = {"run_id", "event_id", "timestamp", "tick", "wall", "layer", "event_type", "caused_by", "data"}


@pytest.fixture
def rl(tmp_path):
    r = RunLog({"dir": str(tmp_path / "run-logs"), "escalate_rules": ["S1", "S2", "S8"]}, logger=EventLogger("rl-test"))
    r.on_incident({"incident_id": "inc-0001", "type": "traffic_jam", "zone_id": "industrial"})
    r.on_decision({"id": "math-000002", "origin": "llm", "explanation": "LLM proposal in time"})
    return r


def outcome(status, **kw):
    return {"incident_id": "inc-0001", "decision_id": "math-000002", "target_id": "trf-01-signal", "action": "priority",
            "correlation_id": "rd0000407-TRF-01.avg_speed", "status": status, **kw}


def lines(rl):
    path = rl.dir / "run-42-001.brain.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines()]


def test_sent_command_is_a_decision_joined_to_the_twins_action(rl):
    [(etype, data)] = rl.on_outcome(outcome("sent", command_id="brain-tpqnuv-000001"))
    assert etype == "decision"
    assert data["chosen_action"] == "priority trf-01-signal"
    assert data["idempotency_key"] == "brain-tpqnuv-000001"        # the Twin's action event carries the same key
    assert data["incident"] == "traffic jam in industrial (inc-0001)" and data["origin"] == "llm"
    assert data["reading_ids"] == ["rd0000407-TRF-01.avg_speed"]


def test_refused_by_a_guardian_rule_also_escalates(rl):
    events = rl.on_outcome(outcome("refused", rule="S8", detail="no fresh trusted Guardian verdict"))
    assert [e for e, _ in events] == ["decision", "escalation"]
    assert events[0][1]["chosen_action"] is None and events[0][1]["reason"].startswith("S8:")
    assert "A person must check" in events[1][1]["reason"]


def test_refused_by_cooldown_is_a_decision_only(rl):
    assert [e for e, _ in rl.on_outcome(outcome("refused", rule="S4", detail="cooldown"))] == ["decision"]


def test_acks_and_failures_are_left_to_the_twin(rl):
    assert rl.on_outcome(outcome("acknowledged")) == [] and rl.on_outcome(outcome("failed")) == []


def test_lines_have_the_twins_fields_and_numbering_continues(rl, tmp_path):
    for etype, data in rl.on_outcome(outcome("sent", command_id="c1")):
        rl.write(STAMP, etype, data)
    rl2 = RunLog({"dir": str(tmp_path / "run-logs")}, logger=EventLogger("rl-test2"))     # a restarted module
    rl2.write(STAMP, "decision", {"incident": "x", "chosen_action": None})
    first, second = lines(rl)
    assert set(first) == TWIN_KEYS and first["layer"] == "brain" and first["event_type"] == "decision"
    assert (first["run_id"], first["tick"], first["timestamp"]) == ("run-42-001", 312, "2026-12-10T09:30:49.000Z")
    assert first["event_id"] == f"brain-{rl.session}-000001" and second["event_id"].endswith("-000002")
    assert first["event_id"] != "brain-000001"        # never the stand-in's ids: the dashboard keeps one per id
    assert "chosen_action" not in second["data"]                    # null fields are left out


def test_parse_reads_plain_and_sealed_messages():
    assert parse('{"a": 1}') == {"a": 1}
    assert parse(json.dumps({"body": json.dumps({"b": 2}), "hmac": "x"})) == {"b": 2}
    assert parse("not json") is None


def test_the_twin_dashboard_looks_where_the_brain_writes():
    import yaml
    twin = yaml.safe_load((config.BRAIN_ROOT.parent / "twin" / "config" / "twin.yaml").read_text())
    assert "../brain/run-logs" in twin["dashboard"]["sources"]
    assert config.load("runlog")["dir"] == "run-logs"


def test_launcher_starts_the_runlog_with_the_real_twin():
    import run
    cfg = config.load("launch")
    args = argparse.Namespace(mock_llm=True, mocks="guardian", real_twin=True, real_guardian=False, only=None, without=None)
    assert run.select(args, cfg)["runlog"] == "src.runlog"
    args.real_twin = False
    args.mocks = "all"
    assert "runlog" not in run.select(args, cfg)


def test_a_sent_decision_points_at_its_reading(rl):
    rl.write_events(STAMP, rl.on_outcome(outcome("sent", command_id="c1")))
    [line] = lines(rl)
    # the Twin's dashboard accepts a reading_id in caused_by and finds the reading event itself
    assert line["caused_by"] == ["rd0000407-TRF-01.avg_speed"]


def test_an_escalation_points_at_the_refused_decision(rl):
    ids = rl.write_events(STAMP, rl.on_outcome(outcome("refused", rule="S8", detail="no fresh trusted Guardian verdict")))
    decision, escalation = lines(rl)
    assert decision["caused_by"] == ["rd0000407-TRF-01.avg_speed"]
    assert escalation["caused_by"] == [decision["event_id"]] and ids == [decision["event_id"], escalation["event_id"]]


def test_a_decision_without_a_reading_has_no_cause(rl):
    rl.write_events(STAMP, rl.on_outcome(outcome("sent", command_id="c1", correlation_id=None)))
    [line] = lines(rl)
    assert line["caused_by"] == []
