import os
import subprocess
import sys
from pathlib import Path

import pytest

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"


@pytest.mark.parametrize("script,name", [
    ("twin_fake_reading.py", "fake_reading"),
    ("twin_stuck_sensor.py", "stuck_sensor"),
    ("twin_replay_exact.py", "replay_exact"),
    ("twin_real_jam.py", "real_jam"),
])
def test_plan_mode_needs_no_key_and_no_twin(script, name):
    env = {k: v for k, v in os.environ.items() if k != "TWIN_KEY_SCENARIO"}
    done = subprocess.run([sys.executable, str(SCENARIOS / script), "--plan"],
                          capture_output=True, text=True, timeout=30, env=env)
    assert done.returncode == 0
    assert name in done.stdout
    assert "reset" in done.stdout
