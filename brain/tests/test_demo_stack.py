"""tools/demo_stack.py: the shared demo keys are made once, kept private and reused."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import demo_stack  # noqa: E402


def test_keys_are_made_once_private_and_reused(tmp_path):
    path = tmp_path / "secrets" / "demo-keys.env"
    first = demo_stack.demo_keys(path)
    assert set(first) == set(demo_stack.SHARED_KEYS) and all(len(v) >= 32 for v in first.values())
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert demo_stack.demo_keys(path) == first                 # the Guardian and the relay keep their keys


def test_a_missing_key_is_added_the_others_kept(tmp_path):
    path = tmp_path / "demo-keys.env"
    path.write_text("BRAIN_API_KEY=kept-value-123456\n# comment\n")
    keys = demo_stack.demo_keys(path)
    assert keys["BRAIN_API_KEY"] == "kept-value-123456" and keys["GUARDIAN_HMAC_KEY"]


def test_read_env_ignores_comments_and_quotes(tmp_path):
    path = tmp_path / ".env"
    path.write_text('# x\nTWIN_KEY_CITY_BRAIN="abc"\n\nTWIN_KEY_SCENARIO=def\n')
    assert demo_stack.read_env(path) == {"TWIN_KEY_CITY_BRAIN": "abc", "TWIN_KEY_SCENARIO": "def"}
