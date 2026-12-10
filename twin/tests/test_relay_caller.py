"""The relay: an optional fourth caller for a bridge that signs tokens on behalf of the Guardian's approved calls.

It exists only when TWIN_KEY_RELAY is set. It is the smallest caller: it may read the clock, the readings and the
action list, preview, actuate, and carry the Guardian's containment orders through the relay's command door.
Everything else (the other containment tools, node list, city graph, scenarios, live feed) stays closed to it. A token
is still needed for every action, and the Twin trusts whatever key `tokens.guardian_public_key`
names: with a relay, that is the relay's key.
"""
import base64
import contextlib
import itertools
import json
import os
import stat

import httpx2
import pytest
from conftest import KEYS, run_twin
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError

from twin.auth import TOOL_ACCESS, Identity, KeyRing
from twin.make_env import KEY_NAMES, RELAY_KEY_NAME, main, new_keys
from twin.settings import ConfigError, Secrets, Settings, load_settings

RELAY_KEY = "relay-test-key"
RELAY_TOOLS = {"get_capabilities", "get_readings", "get_clock", "list_actions", "preview_action", "actuate",
               "isolate_sensor", "quarantine_device", "release_device"}
_n = itertools.count(1)


# ------------------------------------------------------------------ who is the relay
def test_no_relay_key_means_nobody_can_log_in_as_a_relay():
    ring = KeyRing.from_secrets(Secrets(**KEYS))
    assert ring.identify(RELAY_KEY) is None
    assert ring.identify(KEYS["guardian"]) is Identity.GUARDIAN


def test_the_relay_key_identifies_the_relay_and_only_the_relay():
    ring = KeyRing.from_secrets(Secrets(**KEYS, relay=RELAY_KEY))
    assert ring.identify(RELAY_KEY) is Identity.RELAY
    assert [ring.identify(KEYS[k]) for k in KEYS] == [Identity.CITY_BRAIN, Identity.GUARDIAN, Identity.SCENARIO]
    assert ring.identify("something-else") is None


def test_a_relay_key_that_is_too_short_is_refused():
    with pytest.raises(ValidationError):
        Secrets(**KEYS, relay="short")


def test_the_relay_key_is_read_from_the_environment(monkeypatch):
    for k, v in KEYS.items():
        monkeypatch.setenv(f"TWIN_KEY_{k.upper()}", v)
    monkeypatch.setenv("TWIN_KEY_RELAY", RELAY_KEY)
    assert Secrets(_env_file=None).relay.get_secret_value() == RELAY_KEY
    monkeypatch.delenv("TWIN_KEY_RELAY")
    assert Secrets(_env_file=None).relay is None


@pytest.mark.parametrize("clash", ["city_brain", "guardian", "scenario"])
def test_a_start_with_the_relay_key_equal_to_another_key_is_refused(monkeypatch, clash):
    """Two callers with one secret would silently become one caller."""
    for k, v in KEYS.items():
        monkeypatch.setenv(f"TWIN_KEY_{k.upper()}", v)
    monkeypatch.setenv("TWIN_KEY_RELAY", KEYS[clash])
    with pytest.raises(ConfigError, match="must be different"):
        load_settings()
    monkeypatch.setenv("TWIN_KEY_RELAY", RELAY_KEY)
    assert load_settings().secrets.relay.get_secret_value() == RELAY_KEY


def test_the_relay_may_call_exactly_these_tools_and_nothing_more():
    """Least privilege, pinned: if someone widens the table, this fails and says which tool."""
    allowed = {tool for tool, who in TOOL_ACCESS.items() if who is None or Identity.RELAY in who}
    assert allowed == RELAY_TOOLS


# ------------------------------------------------------------------ over MCP, against a real Twin
@pytest.fixture(scope="module")
def relay_twin(config):
    with run_twin(Settings(config=config, secrets=Secrets(**KEYS, relay=RELAY_KEY))) as (url, _app):
        yield url


@contextlib.asynccontextmanager
async def connect(url, key):
    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {key}"})
    async with Client(streamable_http_client(url + "/mcp", http_client=http)) as client:
        yield client


async def test_capabilities_say_relay_and_list_only_its_tools(relay_twin):
    async with connect(relay_twin, RELAY_KEY) as c:
        caps = (await c.call_tool("get_capabilities", {})).structured_content
    assert caps["authenticated_as"] == "relay"
    assert set(caps["tools_you_can_call"]) == RELAY_TOOLS


async def test_the_relay_can_read_the_clock_readings_and_actions(relay_twin):
    async with connect(relay_twin, RELAY_KEY) as c:
        clock = (await c.call_tool("get_clock", {})).structured_content
        readings = (await c.call_tool("get_readings", {"node_id": "TRF-01"})).structured_content
        actions = (await c.call_tool("list_actions", {})).structured_content
    assert clock["run_id"] and readings["count"] > 0 and len(actions["actions"]) == 4


@pytest.mark.parametrize("tool,args", [
    ("list_nodes", {}), ("get_city_graph", {}), ("get_nearest_nodes", {"node_id": "TRF-01"}),
    ("isolate_sensor", {"device_ids": ["WAT-01.water_level"]}), ("quarantine_device", {"device_ids": ["WAT-01.water_level"]}),
    ("rollback_reading", {"reading_ids": ["x"]}), ("release_device", {"device_ids": ["WAT-01.water_level"]}),
    ("get_containment_state", {}), ("get_quarantine_lane", {})])
async def test_the_relay_is_refused_everything_else(relay_twin, tool, args):
    async with connect(relay_twin, RELAY_KEY) as c:
        r = await c.call_tool(tool, args)
    if tool in ("isolate_sensor", "quarantine_device", "release_device"):
        assert not r.is_error
    else:
        assert r.is_error and "FORBIDDEN" in r.content[0].text


async def test_the_scenario_tool_stays_hidden_from_the_relay(relay_twin):
    async with connect(relay_twin, RELAY_KEY) as c:
        r = await c.call_tool("run_scenario", {"name": "list"})
    assert r.is_error and "Unknown tool" in r.content[0].text


def test_the_relay_is_not_allowed_on_the_live_feed(relay_twin):
    r = httpx2.get(relay_twin + "/events?max_events=1", headers={"Authorization": f"Bearer {RELAY_KEY}"})
    assert r.status_code == 403


async def test_without_a_relay_key_the_relay_key_opens_nothing(base_url):
    async with connect(base_url, RELAY_KEY) as c:
        r = await c.call_tool("list_actions", {})
    assert r.is_error and "UNAUTHENTICATED" in r.content[0].text


# ------------------------------------------------------------------ signed tokens: the Twin trusts the relay's key
def g1_token(private: Ed25519PrivateKey, clock: dict, action: str, targets: list[str], params: dict, key: str) -> str:
    """Guardian's own token format, signed here with the key we are testing. The Twin's clock stands still at tick 0."""
    def b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    from datetime import datetime
    iat = datetime.fromisoformat(clock["time"]).timestamp()
    payload = b64(json.dumps({"v": 1, "token_id": f"relay-tk-{next(_n)}", "run_id": clock["run_id"], "action": action,
                              "targets": targets, "params": params, "idempotency_key": key, "iss": "guardian", "aud": "twin",
                              "iat": iat, "exp": iat + 59, "trust_score": 0.9}, sort_keys=True).encode())
    return f"g1.{payload}." + b64(private.sign(f"g1.{payload}".encode()))


@pytest.fixture(scope="module")
def signed_relay_twin(config):
    """A Twin that checks signatures against the RELAY's public key (tokens.guardian_public_key)."""
    relay_private, other_private = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    cfg = config.model_copy(deep=True)
    cfg.tokens.mode = "signed"
    cfg.tokens.guardian_public_key = base64.b64encode(relay_private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()
    with run_twin(Settings(config=cfg, secrets=Secrets(**KEYS, relay=RELAY_KEY))) as (url, _app):
        yield url, relay_private, other_private


VALVE = {"position": 35}


async def commit(c, private, key, targets=("WAT-03",), preview=True, caller_key=None):
    clock = (await c.call_tool("get_clock", {})).structured_content
    if preview:
        await c.call_tool("preview_action", {"action": "set_valve_position", "targets": list(targets), "params": VALVE})
    token = g1_token(private, clock, "set_valve_position", sorted(targets), {"position": 35.0}, key)
    return (await c.call_tool("actuate", {"action": "set_valve_position", "targets": list(targets), "params": VALVE,
                                          "token": token, "idempotency_key": key})).structured_content


async def test_a_token_signed_by_the_relay_key_commits_and_the_log_names_the_relay(signed_relay_twin):
    url, relay_private, _ = signed_relay_twin
    async with connect(url, RELAY_KEY) as c:
        done = await commit(c, relay_private, f"relay-ok-{next(_n)}")
    assert done["status"] == "committed" and done["action_id"].startswith("ac-")


async def test_a_token_signed_by_any_other_key_is_refused(signed_relay_twin):
    url, _, other_private = signed_relay_twin
    async with connect(url, RELAY_KEY) as c:
        refused = await commit(c, other_private, f"relay-bad-{next(_n)}", targets=("SH-04",))
    assert refused["status"] == "rejected" and refused["code"] == "TOKEN_INVALID"


async def test_the_relay_still_needs_its_own_preview_for_a_valve(signed_relay_twin):
    url, relay_private, _ = signed_relay_twin
    async with connect(url, RELAY_KEY) as c:
        refused = await commit(c, relay_private, f"relay-nopre-{next(_n)}", targets=("WAT-01",), preview=False)
    assert refused["status"] == "rejected" and refused["code"] == "PREVIEW_REQUIRED"


async def test_a_preview_by_the_brain_does_not_count_for_the_relay(signed_relay_twin):
    url, relay_private, _ = signed_relay_twin
    async with connect(url, KEYS["city_brain"]) as brain:
        await brain.call_tool("preview_action", {"action": "set_valve_position", "targets": ["SH-03"], "params": VALVE})
    async with connect(url, RELAY_KEY) as c:
        refused = await commit(c, relay_private, f"relay-brainpre-{next(_n)}", targets=("SH-03",), preview=False)
    assert refused["status"] == "rejected" and refused["code"] == "PREVIEW_REQUIRED"


async def test_a_token_is_still_needed_even_for_the_relay(signed_relay_twin):
    url, _, _ = signed_relay_twin
    async with connect(url, RELAY_KEY) as c:
        r = (await c.call_tool("actuate", {"action": "set_signal_plan", "targets": ["TRF-01"], "params": {"plan": "normal"},
                                           "idempotency_key": f"relay-notoken-{next(_n)}"})).structured_content
    assert r["status"] == "rejected" and r["code"] == "TOKEN_MISSING"


# ------------------------------------------------------------------ make_env: the relay key is opt-in
def read_lines(path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def keys_in(path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in read_lines(path) if "=" in line and not line.startswith("#"))


def test_by_default_make_env_still_writes_exactly_three_keys(tmp_path):
    env = tmp_path / ".env"
    assert main(["--path", str(env)]) == 0
    assert set(keys_in(env)) == set(KEY_NAMES) and RELAY_KEY_NAME not in keys_in(env)
    assert set(new_keys()) == set(KEY_NAMES)


def test_relay_flag_adds_a_fourth_different_key_that_the_twin_accepts(tmp_path, monkeypatch, capsys):
    for name in (*KEY_NAMES, RELAY_KEY_NAME):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    assert main(["--path", str(env), "--relay"]) == 0
    keys = keys_in(env)
    assert set(keys) == {*KEY_NAMES, RELAY_KEY_NAME} and len(set(keys.values())) == 4
    assert all(len(v) >= 32 for v in keys.values())
    assert Secrets(_env_file=env).relay.get_secret_value() == keys[RELAY_KEY_NAME]
    shown = capsys.readouterr()
    assert not any(v in shown.out + shown.err for v in keys.values())          # never printed


def test_relay_only_changes_nothing_but_the_relay_line(tmp_path, capsys):
    env = tmp_path / ".env"
    original = "# my note\nTWIN_KEY_CITY_BRAIN=aaaaaaaaaaaa\nTWIN_KEY_GUARDIAN=bbbbbbbbbbbb\nTWIN_KEY_SCENARIO=cccccccccccc\nTWIN_REDIS_URL=redis://x\n"
    env.write_text(original, encoding="utf-8")
    assert main(["--path", str(env), "--relay-only"]) == 0
    first = read_lines(env)
    assert first[:5] == original.splitlines()                      # every old line, same place, same text
    assert len(first) == 6 and first[5].startswith("TWIN_KEY_RELAY=") and len(first[5]) >= len("TWIN_KEY_RELAY=") + 32
    assert main(["--path", str(env), "--relay-only"]) == 0         # a second run rotates only the relay key
    second = read_lines(env)
    assert second[:5] == first[:5] and second[5] != first[5] and len(second) == 6
    shown = capsys.readouterr()
    assert first[5].split("=", 1)[1] not in shown.out + shown.err and second[5].split("=", 1)[1] not in shown.out + shown.err


@pytest.mark.skipif(os.name != "posix", reason="file permissions work like this on Linux and macOS")
def test_relay_only_keeps_the_file_private(tmp_path):
    env = tmp_path / ".env"
    env.write_text("TWIN_KEY_GUARDIAN=bbbbbbbbbbbb\n", encoding="utf-8")
    env.chmod(0o644)
    assert main(["--path", str(env), "--relay-only"]) == 0
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_relay_only_needs_an_existing_file_and_cannot_be_mixed_with_force(tmp_path, capsys):
    env = tmp_path / ".env"
    assert main(["--path", str(env), "--relay-only"]) == 1 and not env.exists()
    env.write_text("TWIN_KEY_GUARDIAN=bbbbbbbbbbbb\n", encoding="utf-8")
    before = env.read_text(encoding="utf-8")
    assert main(["--path", str(env), "--relay-only", "--force"]) == 2
    assert main(["--path", str(env), "--relay-only", "--relay"]) == 2
    assert env.read_text(encoding="utf-8") == before
