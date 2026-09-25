"""Wyoming config entries in Home Assistant, created by ``scripts/ha_add_wyoming.py``.

The suite is stateful against the singleton HA: the first test deletes every
``wyoming`` entry (and nothing else) so the "before the script" state is
re-creatable on every run. Tests run in file order; later tests build on the
entries the first test creates.

Home Assistant 2026.9.3 exposes no entry ``data`` over REST or WebSocket
(``ConfigEntry.as_json_fragment``), so host and port are read from HA's own
persisted ``core.config_entries`` store, joined by ``entry_id``.

No test or fixture here takes the ``env`` fixture directly except
``redacted_env``: pytest prints a failing frame's arguments, and ``env`` holds
``HA_TOKEN``. Everything else receives ``RedactedEnv``, the client (whose
``repr`` redacts the token) or non-secret values.
"""

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from helpers.env import Env, require
from helpers.ha_client import (
    HaAuthError,
    HaClient,
    HaConnectionError,
    stored_entry_data,
)

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
SCRIPT = REPO_ROOT / "scripts" / "ha_add_wyoming.py"
ENTRY_PATH = "/api/config/config_entries/entry"
DOMAIN = "wyoming"
EXPECTED_PORTS = [10200, 10300]
ENTITY_WAIT_SECONDS = 60
SCRIPT_TIMEOUT_SECONDS = 120


class RedactedEnv(Env):
    """``Env`` whose ``repr`` names only the keys, so a failing frame cannot print a value."""

    def __repr__(self) -> str:
        return f"RedactedEnv(path={str(self.path)!r}, keys={sorted(self)!r})"


@pytest.fixture(scope="module")
def redacted_env(env) -> RedactedEnv:
    return RedactedEnv(env, env.path)


@pytest.fixture(scope="module")
def ha(redacted_env) -> HaClient:
    return HaClient.from_env(redacted_env)


@pytest.fixture(scope="module")
def ha_url(redacted_env) -> str:
    return require(redacted_env, "HA_URL")


@pytest.fixture(scope="module")
def wyoming_endpoints(redacted_env) -> list[tuple[str, int]]:
    host = require(redacted_env, "WYOMING_HOST")
    ports = (int(require(redacted_env, key)) for key in ("WHISPER_PORT", "PIPER_PORT"))
    return sorted((host, port) for port in ports)


def _wyoming_entries(client: HaClient) -> list[dict]:
    entries = client.get(f"{ENTRY_PATH}?domain={DOMAIN}")
    # The domain filter is server-side; re-check it so a filter that is ignored
    # can never widen what the caller acts on.
    assert all(entry["domain"] == DOMAIN for entry in entries), [e["domain"] for e in entries]
    return entries


def _other_entry_ids(client: HaClient) -> set[str]:
    return {entry["entry_id"] for entry in client.get(ENTRY_PATH) if entry["domain"] != DOMAIN}


def _run_script() -> subprocess.CompletedProcess:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        check=False,
        capture_output=True,
        text=True,
        timeout=SCRIPT_TIMEOUT_SECONDS,
        cwd=REPO_ROOT,
    )
    print(f"script exit={proc.returncode}")
    print(f"script stdout: {proc.stdout.strip()}")
    print(f"script stderr: {proc.stderr.strip()}")
    return proc


@pytest.mark.stack
def test_script_creates_two_entries(ha, data_root, wyoming_endpoints):
    assert [port for _, port in wyoming_endpoints] == EXPECTED_PORTS
    others_before = _other_entry_ids(ha)

    for entry in _wyoming_entries(ha):
        print(f"deleting wyoming entry {entry['entry_id']} ({entry['title']})")
        ha.delete(f"{ENTRY_PATH}/{entry['entry_id']}")
    assert _wyoming_entries(ha) == []

    proc = _run_script()
    assert proc.returncode == 0

    entries = _wyoming_entries(ha)
    stored = stored_entry_data(data_root, [entry["entry_id"] for entry in entries])
    endpoints = {entry_id: (data["host"], data["port"]) for entry_id, data in stored.items()}
    for entry in entries:
        print(f"entry {entry['entry_id']} title={entry['title']!r} endpoint={endpoints[entry['entry_id']]}")
    assert len(entries) == 2
    assert sorted(endpoints.values()) == wyoming_endpoints

    reported = json.loads(proc.stdout)
    assert {item["entry_id"] for item in reported} == {entry["entry_id"] for entry in entries}
    assert all(item["created"] for item in reported)
    assert _other_entry_ids(ha) == others_before


@pytest.mark.stack
def test_script_is_idempotent(ha):
    before = {entry["entry_id"] for entry in _wyoming_entries(ha)}
    assert len(before) == 2

    proc = _run_script()
    assert proc.returncode == 0

    after = {entry["entry_id"] for entry in _wyoming_entries(ha)}
    assert after == before
    reported = json.loads(proc.stdout)
    assert {item["entry_id"] for item in reported} == before
    assert not any(item["created"] for item in reported)


def _wyoming_speech_entities(client: HaClient, entry_ids: set[str]) -> dict[str, list[dict]]:
    registry = asyncio.run(client.ws_call("config/entity_registry/list"))
    selected: dict[str, list[dict]] = {"stt": [], "tts": []}
    for item in registry:
        domain = item["entity_id"].split(".", 1)[0]
        if domain in selected and item["platform"] == DOMAIN and item["config_entry_id"] in entry_ids:
            selected[domain].append(item)
    return selected


@pytest.mark.stack
def test_stt_and_tts_entities_exist(ha):
    entry_ids = {entry["entry_id"] for entry in _wyoming_entries(ha)}
    assert len(entry_ids) == 2

    deadline = time.monotonic() + ENTITY_WAIT_SECONDS
    while True:
        selected = _wyoming_speech_entities(ha, entry_ids)
        states = {state["entity_id"]: state["state"] for state in ha.get("/api/states")}
        found = [item["entity_id"] for items in selected.values() for item in items]
        ready = (
            len(selected["stt"]) == 1
            and len(selected["tts"]) == 1
            and all(states.get(entity_id) not in (None, "unavailable") for entity_id in found)
        )
        if ready or time.monotonic() >= deadline:
            break
        time.sleep(2)

    for domain, items in selected.items():
        for item in items:
            print(
                f"{domain} entity {item['entity_id']} platform={item['platform']} "
                f"config_entry_id={item['config_entry_id']} state={states.get(item['entity_id'])!r}"
            )
    assert len(selected["stt"]) == 1, found
    assert len(selected["tts"]) == 1, found
    for entity_id in found:
        assert entity_id in states, f"{entity_id} has no state"
        assert states[entity_id] != "unavailable", f"{entity_id} is unavailable"


@pytest.mark.stack
def test_bad_token_rejected(ha_url):
    client = HaClient(ha_url, "x")

    with pytest.raises(HaAuthError) as rest:
        client.get("/api/")
    assert rest.value.status == 401

    with pytest.raises(HaAuthError) as ws:
        asyncio.run(client.ws_call("ping"))
    assert "auth_invalid" in str(ws.value)


SENTINEL_TOKEN = "sentinel-token-must-not-appear-0123456789"
CLOSED_URL = "http://127.0.0.1:1"


def _full_repr(excinfo: pytest.ExceptionInfo) -> str:
    return str(
        excinfo.getrepr(
            showlocals=True, funcargs=True, truncate_locals=False, truncate_args=False, chain=True
        )
    )


def test_transport_error_does_not_leak_token():
    client = HaClient(CLOSED_URL, SENTINEL_TOKEN, timeout=5)

    with pytest.raises(Exception) as rest:
        client.get("/api/")
    assert SENTINEL_TOKEN not in _full_repr(rest)
    assert isinstance(rest.value, HaConnectionError)

    with pytest.raises(Exception) as ws:
        asyncio.run(client.ws_call("ping"))
    assert SENTINEL_TOKEN not in _full_repr(ws)
    assert isinstance(ws.value, HaConnectionError)
    assert SENTINEL_TOKEN not in repr(client)


def test_redacted_env_failure_does_not_leak_token(tmp_path):
    env = RedactedEnv({"HA_TOKEN": SENTINEL_TOKEN}, tmp_path / ".env")

    with pytest.raises(RuntimeError) as missing:
        require(env, "WYOMING_HOST")
    assert SENTINEL_TOKEN not in _full_repr(missing)
    assert SENTINEL_TOKEN not in repr(env)


def test_missing_token_names_h1_0(tmp_path):
    env = Env({"HA_URL": "http://localhost:8123", "HA_TOKEN": ""}, tmp_path / ".env")

    with pytest.raises(RuntimeError, match="H1.0"):
        HaClient.from_env(env)
