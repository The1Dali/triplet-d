"""The run log's start-up check: refuse to start when its folders cannot be written."""
import pytest

from twin.app import create_app
from twin.generator import generate
from twin.runlog import RunLog
from twin.scenarios import ScenarioBook
from twin.settings import Secrets, Settings, load_config
from twin.sim import Simulation

KEYS = {"city_brain": "brain-test-key", "guardian": "guardian-test-key", "scenario": "scenario-test-key"}


def make_runlog(parts_dir, merged_dir, enabled=True):
    cfg = load_config()
    cfg.logging.enabled = enabled
    cfg.logging.parts_dir, cfg.logging.merged_dir = str(parts_dir), str(merged_dir)
    topo, _ = generate(cfg)
    sim = Simulation(topo, cfg)
    return RunLog(cfg.logging, sim, ScenarioBook(sim), {"seed": 42})


def check_files_left(root):
    return list(root.rglob(".twin-write-check-*"))


def test_creates_missing_folders_and_leaves_no_check_file(tmp_path):
    parts, merged = tmp_path / "parts", tmp_path / "merged"
    make_runlog(parts, merged).ensure_folders_writable()
    assert parts.is_dir() and merged.is_dir()
    assert list(parts.iterdir()) == [] and list(merged.iterdir()) == []


def test_merged_folder_that_is_a_file_is_refused(tmp_path):
    merged = tmp_path / "merged"
    merged.write_text("not a folder")
    with pytest.raises(RuntimeError, match="merged_dir") as exc:
        make_runlog(tmp_path / "parts", merged).ensure_folders_writable()
    message = str(exc.value)
    assert str(merged) in message and "logging.enabled: false" in message and "permissions" in message
    assert check_files_left(tmp_path) == []


def test_parts_folder_that_is_a_file_is_refused(tmp_path):
    parts = tmp_path / "parts"
    parts.write_text("not a folder")
    with pytest.raises(RuntimeError, match="parts_dir"):
        make_runlog(parts, tmp_path / "merged").ensure_folders_writable()
    assert check_files_left(tmp_path) == []


def test_logging_off_ignores_bad_folders(tmp_path):
    bad = tmp_path / "bad"
    bad.write_text("x")
    make_runlog(bad, bad, enabled=False).ensure_folders_writable()
    assert bad.read_text() == "x"


def test_start_up_refuses_a_merged_folder_that_is_a_file(tmp_path, config):
    merged = tmp_path / "merged"
    merged.write_text("not a folder")
    cfg = config.model_copy(deep=True)
    cfg.logging.enabled = True
    cfg.logging.parts_dir, cfg.logging.merged_dir = str(tmp_path / "parts"), str(merged)
    with pytest.raises(RuntimeError, match="merged_dir"):
        create_app(Settings(config=cfg, secrets=Secrets(**KEYS)))
