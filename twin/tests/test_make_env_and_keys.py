"""Random keys (python -m twin.make_env), the warning for the public placeholder keys, and no Phase 1 names where partners look."""
import logging
import os
import stat
from pathlib import Path

import pytest

from twin.app import create_app
from twin.make_env import KEY_NAMES, main, merge_env, new_keys, write_env
from twin.settings import PLACEHOLDER_KEYS, TWIN_ROOT, Secrets, Settings, placeholder_key_names

PLACEHOLDERS = {"city_brain": "dev-city-brain-key-change-me", "guardian": "dev-guardian-key-change-me",
                "scenario": "dev-scenario-key-change-me"}
REAL_LOOKING = {"city_brain": "brain-test-key", "guardian": "guardian-test-key", "scenario": "scenario-test-key"}


def read_keys(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.startswith("#"):
            name, value = line.split("=", 1)
            out[name] = value
    return out


# ------------------------------------------------------------------ the key script
def test_new_keys_are_random_long_and_different():
    a, b = new_keys(), new_keys()
    assert set(a) == set(KEY_NAMES)
    assert len(set(a.values())) == 3                       # the three keys differ from each other
    assert a != b                                          # and a second run gives other keys
    for value in a.values():
        assert len(value) >= 32
        assert value not in PLACEHOLDER_KEYS


def test_the_file_it_writes_is_accepted_by_the_twin(tmp_path, monkeypatch):
    for name in KEY_NAMES:
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    write_env(env)
    secrets = Secrets(_env_file=env)                       # same checks as a real start: length and three different keys
    assert placeholder_key_names(secrets) == []
    assert secrets.city_brain.get_secret_value() == read_keys(env)["TWIN_KEY_CITY_BRAIN"]


@pytest.mark.skipif(os.name != "posix", reason="file permissions work like this on Linux and macOS")
def test_the_file_is_only_readable_by_its_owner(tmp_path):
    env = tmp_path / ".env"
    write_env(env)
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    env.write_text("TWIN_KEY_GUARDIAN=old\n", encoding="utf-8")
    env.chmod(0o644)                                       # an old, too open file
    write_env(env, force=True)
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_it_does_not_overwrite_without_force(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text("keep me\n", encoding="utf-8")
    with pytest.raises(FileExistsError):
        write_env(env)
    assert main(["--path", str(env)]) == 1
    assert "--force" in capsys.readouterr().err
    assert env.read_text(encoding="utf-8") == "keep me\n"


def test_force_replaces_only_the_three_key_lines(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# my note\nTWIN_KEY_GUARDIAN=old-guardian\nTWIN_TIMESCALE_DSN=postgresql://x\n"
                   "TWIN_KEY_GUARDIAN=duplicate\n# TWIN_KEY_SCENARIO=commented out\n", encoding="utf-8")
    write_env(env, force=True)
    text = env.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines[0] == "# my note"                        # the other lines stay, in their place
    assert "TWIN_TIMESCALE_DSN=postgresql://x" in lines
    assert "# TWIN_KEY_SCENARIO=commented out" in lines
    assert "old-guardian" not in text and "duplicate" not in text
    keys = read_keys(env)
    assert set(keys) == set(KEY_NAMES) | {"TWIN_TIMESCALE_DSN"}
    for name in KEY_NAMES:                                 # exactly one line per key, even the ones that were missing
        assert sum(1 for line in lines if line.startswith(name + "=")) == 1
    assert not list(tmp_path.glob("*.tmp"))                # no side file left behind


def test_merge_env_on_a_file_without_a_trailing_newline():
    out = merge_env("TWIN_TIMESCALE_DSN=postgresql://x", dict.fromkeys(KEY_NAMES, "k" * 32))
    assert out.splitlines()[0] == "TWIN_TIMESCALE_DSN=postgresql://x"
    assert out.endswith("\n")


def test_the_script_never_prints_a_key(tmp_path, capsys):
    env = tmp_path / ".env"
    assert main(["--path", str(env)]) == 0
    shown = capsys.readouterr()
    for value in read_keys(env).values():
        assert value not in shown.out and value not in shown.err


# ------------------------------------------------------------------ the placeholder warning
def test_placeholder_names_are_found_and_values_are_not_returned():
    names = placeholder_key_names(Secrets(**PLACEHOLDERS))
    assert names == ["TWIN_KEY_CITY_BRAIN", "TWIN_KEY_GUARDIAN", "TWIN_KEY_SCENARIO"]
    assert not any(v in " ".join(names) for v in PLACEHOLDERS.values())
    assert placeholder_key_names(Secrets(**REAL_LOOKING)) == []


def test_a_placeholder_in_the_wrong_slot_still_counts():
    mixed = Secrets(city_brain="dev-scenario-key-change-me", guardian="guardian-test-key", scenario="scenario-test-key")
    assert placeholder_key_names(mixed) == ["TWIN_KEY_CITY_BRAIN"]


def test_the_placeholder_list_matches_env_example():
    """If someone edits .env.example, the check must follow, or the warning goes silent."""
    values = {v for k, v in read_keys(TWIN_ROOT / ".env.example").items() if k in KEY_NAMES}
    assert values == set(PLACEHOLDER_KEYS)


def warnings_of(caplog) -> str:
    return " ".join(r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING and "PLACEHOLDER" in r.getMessage())


def test_start_warns_about_placeholder_keys(config, caplog):
    caplog.set_level(logging.WARNING, logger="twin")
    create_app(Settings(config=config, secrets=Secrets(**PLACEHOLDERS)))
    text = warnings_of(caplog)
    assert "TWIN_KEY_CITY_BRAIN" in text and "TWIN_KEY_GUARDIAN" in text and "TWIN_KEY_SCENARIO" in text
    assert "this machine only" in text                     # the default config listens on 127.0.0.1
    assert "make_env" in text
    assert not any(v in caplog.text for v in PLACEHOLDERS.values())     # the warning names the keys, it never prints them


def test_start_warns_louder_when_other_machines_can_reach_it(config, caplog):
    caplog.set_level(logging.WARNING, logger="twin")
    open_config = config.model_copy(deep=True)
    open_config.server.host = "0.0.0.0"                    # what the Docker entrypoint does
    create_app(Settings(config=open_config, secrets=Secrets(**PLACEHOLDERS)))
    assert "every network interface" in warnings_of(caplog)


def test_start_is_quiet_with_random_keys(config, caplog):
    caplog.set_level(logging.WARNING, logger="twin")
    create_app(Settings(config=config, secrets=Secrets(**REAL_LOOKING)))
    assert warnings_of(caplog) == ""


# ------------------------------------------------------------------ names partners and the jury see
@pytest.mark.parametrize("relative", ["pyproject.toml", "src/twin/__init__.py", "src/twin/mcp_server.py",
                                      "src/twin/dashboard/__main__.py", "mocks/mock_brain.py", "mocks/mock_guardian.py"])
def test_no_phase_1_triplet_name_where_partners_look(relative):
    assert "Triplet 04" not in (TWIN_ROOT / relative).read_text(encoding="utf-8")


@pytest.mark.parametrize("relative", ["mocks/mock_brain.py", "mocks/mock_guardian.py"])
def test_stand_ins_do_not_name_the_old_partners(relative):
    text = (TWIN_ROOT / relative).read_text(encoding="utf-8")
    assert "CIVIS" not in text and "9antra" not in text


def test_run_log_docstring_has_no_double_period():
    assert ")." + "." not in (TWIN_ROOT / "src/twin/runlog.py").read_text(encoding="utf-8")
