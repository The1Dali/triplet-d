import stat
import pytest
from twin import compose_env

TWIN_KEYS = {"TWIN_KEY_CITY_BRAIN": "a"*16, "TWIN_KEY_GUARDIAN": "b"*16,
             "TWIN_KEY_SCENARIO": "c"*16, "TWIN_KEY_RELAY": "d"*16}
SHARED = {"TWIN_HMAC_KEY", "TWIN_API_KEY", "GUARDIAN_HMAC_KEY", "BRAIN_API_KEY", "OPS_API_KEY", "TWIN_TOOLS_API_KEY"}

def test_build_env_has_all_twelve_names():
    out = compose_env.build_env(TWIN_KEYS, {}, uid=1000, gid=1000)
    assert set(out) == {"HOST_UID", "HOST_GID", *TWIN_KEYS, *SHARED}
    assert out["HOST_UID"] == "1000"

def test_shared_value_is_kept_and_missing_is_generated():
    out = compose_env.build_env(TWIN_KEYS, {"BRAIN_API_KEY": "x"*20}, uid=1, gid=1)
    assert out["BRAIN_API_KEY"] == "x"*20
    assert len(out["OPS_API_KEY"]) == 48

def test_missing_twin_key_is_refused():
    with pytest.raises(SystemExit) as e:
        compose_env.build_env({"TWIN_KEY_RELAY": "d"*16}, {}, uid=1, gid=1)
    assert e.value.code == 2

def test_write_env_is_private_and_prints_no_value(tmp_path, capsys):
    target = tmp_path / "compose.env"
    compose_env.write_env(target, {"TWIN_KEY_RELAY": "secretvalue123"})
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    shown = capsys.readouterr()
    assert "secretvalue123" not in shown.out + shown.err
    assert "TWIN_KEY_RELAY" in shown.out

def test_short_value_is_refused_by_name():
    with pytest.raises(SystemExit) as e:
        compose_env.build_env(TWIN_KEYS, {"OPS_API_KEY": "short"}, uid=1, gid=1)
    assert e.value.code == 2

def test_dollar_sign_is_refused_by_name():
    with pytest.raises(SystemExit) as e:
        compose_env.build_env(TWIN_KEYS, {"OPS_API_KEY": "abc$defgh1234"}, uid=1, gid=1)
    assert e.value.code == 2
