"""The ``Local`` and ``Claude`` Assist pipelines, created by ``scripts/ha_create_pipeline.py``.

The ``stack`` tests run against the singleton HA and build on each other in
file order: the default invocation (``Local``) twice, then the ``Claude``
invocation (``--name Claude --agent anthropic --prefer-local-intents
--set-preferred``), then the default invocation again, then text runs on the
preferred pipeline. They leave ``Local`` and ``Claude`` in place with ``Claude``
preferred; nothing here deletes a pipeline or edits one except through the
script. The ``Claude`` tests need the ``anthropic`` entry that
``scripts/ha_add_anthropic.py`` creates; the France run calls Claude once.

The stub tests need no stack. They point ``--url`` at an in-process WebSocket
stub that speaks the HA auth handshake, answers ``config/entity_registry/list``
with a canned registry, answers every other command with an empty success, and
records every command type it receives.

No test or fixture takes the ``env`` fixture directly except ``redacted_env``:
pytest prints a failing frame's arguments, and ``env`` holds ``HA_TOKEN``.

Verified against home-assistant/core tag 2026.9.3: see the script's docstring.
"""

import asyncio
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Self

import pytest
from helpers.env import Env, require
from helpers.ha_client import HaClient
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import WebSocketException

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
SCRIPT = REPO_ROOT / "scripts" / "ha_create_pipeline.py"
SCRIPT_TIMEOUT_SECONDS = 120
PIPELINE_NAME = "Local"
CONVERSATION_ENGINE = "conversation.home_assistant"
CLAUDE_NAME = "Claude"
# The conversation entity of the anthropic entry on the NUC (scripts/ha_add_anthropic.py).
CLAUDE_ENGINE = "conversation.claude_conversation"
CLAUDE_ARGS = ("--name", CLAUDE_NAME, "--agent", "anthropic", "--prefer-local-intents", "--set-preferred")
CREATE = "assist_pipeline/pipeline/create"
UPDATE = "assist_pipeline/pipeline/update"
SET_PREFERRED = "assist_pipeline/pipeline/set_preferred"
REGISTRY_LIST = "config/entity_registry/list"
# Every field Claude takes from the same selection as Local.
SHARED_FIELDS = (
    "language",
    "conversation_language",
    "stt_engine",
    "stt_language",
    "tts_engine",
    "tts_language",
    "tts_voice",
    "wake_word_entity",
    "wake_word_id",
)
RUN_TIMEOUT_SECONDS = 120
WS_MAX_MESSAGE_BYTES = 16 * 1024 * 1024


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
def piper_voice(redacted_env) -> str:
    return require(redacted_env, "PIPER_VOICE")


def _run_script(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        check=False,
        capture_output=True,
        text=True,
        timeout=SCRIPT_TIMEOUT_SECONDS,
        cwd=REPO_ROOT,
        env=env,
    )
    print(f"script exit={proc.returncode}")
    print(f"script stdout: {proc.stdout.strip()}")
    print(f"script stderr: {proc.stderr.strip()}")
    return proc


def _pipelines(client: HaClient) -> dict:
    return asyncio.run(client.ws_call("assist_pipeline/pipeline/list"))


def _named(listing: dict, name: str) -> list[dict]:
    return [p for p in listing["pipelines"] if p["name"] == name]


def _named_local(listing: dict) -> list[dict]:
    return _named(listing, PIPELINE_NAME)


def _wyoming_entity_ids(client: HaClient) -> set[str]:
    registry = asyncio.run(client.ws_call(REGISTRY_LIST))
    return {
        item["entity_id"]
        for item in registry
        if item["platform"] == "wyoming" and item["entity_id"].split(".", 1)[0] in ("stt", "tts")
    }


def _anthropic_conversation_entities(client: HaClient) -> list[str]:
    registry = asyncio.run(client.ws_call(REGISTRY_LIST))
    return sorted(
        item["entity_id"]
        for item in registry
        if item.get("platform") == "anthropic" and item["entity_id"].split(".", 1)[0] == "conversation"
    )


def _enabled_wyoming_engines(client: HaClient) -> dict[str, str]:
    """``{"stt": id, "tts": id}``: the one enabled, live ``wyoming`` entity of each domain (as V1)."""
    registry = asyncio.run(client.ws_call(REGISTRY_LIST))
    found: dict[str, list[str]] = {"stt": [], "tts": []}
    for item in registry:
        domain = item["entity_id"].split(".", 1)[0]
        if domain in found and item.get("platform") == "wyoming" and item.get("disabled_by") is None:
            found[domain].append(item["entity_id"])
    assert all(len(ids) == 1 for ids in found.values()), f"expected one enabled wyoming stt and tts, found {found}"
    engines = {domain: ids[0] for domain, ids in found.items()}
    for entity_id in engines.values():
        state = client.get(f"/api/states/{entity_id}")["state"]
        assert state != "unavailable", f"{entity_id} is unavailable"
    return engines


@pytest.mark.stack
def test_local_pipeline_exists_with_wyoming_engines(ha, piper_voice):
    preferred_before = _pipelines(ha)["preferred_pipeline"]
    proc = _run_script()
    assert proc.returncode == 0

    listing = _pipelines(ha)
    local = _named_local(listing)
    print(f"Local pipelines: {json.dumps(local)}")
    print(f"preferred_pipeline: {listing['preferred_pipeline']}")
    assert len(local) == 1
    pipeline = local[0]
    assert pipeline["stt_engine"].startswith("stt.")
    assert pipeline["tts_engine"].startswith("tts.")
    # The default invocation never changes which pipeline is preferred.
    assert listing["preferred_pipeline"] == preferred_before
    assert proc.stdout.strip() == pipeline["id"]

    wyoming = _wyoming_entity_ids(ha)
    assert pipeline["stt_engine"] in wyoming
    assert pipeline["tts_engine"] in wyoming
    assert pipeline["conversation_engine"] == CONVERSATION_ENGINE
    assert pipeline["language"] == "en"
    assert pipeline["conversation_language"] == "en"
    assert pipeline["stt_language"] == "en"
    assert pipeline["tts_language"] == "en_US"
    assert pipeline["tts_voice"] == piper_voice


@pytest.mark.stack
def test_script_is_idempotent(ha):
    listing_before = _pipelines(ha)
    before = _named_local(listing_before)
    assert len(before) == 1, "runs after test_local_pipeline_exists_with_wyoming_engines, which creates Local"

    proc = _run_script()
    assert proc.returncode == 0

    listing = _pipelines(ha)
    after = _named_local(listing)
    assert len(after) == 1
    assert after == before
    assert proc.stdout.strip() == after[0]["id"]
    assert listing == listing_before
    assert not re.search(r"^(created|updated|preferred) ", proc.stderr, re.MULTILINE)


# --- stack tests: Claude ------------------------------------------------------


@pytest.mark.stack
def test_claude_pipeline_created_and_preferred(ha):
    before = _pipelines(ha)
    local_before = _named_local(before)
    assert len(local_before) == 1, "runs after the Local tests above"
    assert _anthropic_conversation_entities(ha) == [CLAUDE_ENGINE], "needs the anthropic entry (ha_add_anthropic.py)"

    proc = _run_script(*CLAUDE_ARGS)
    assert proc.returncode == 0

    after = _pipelines(ha)
    claude = _named(after, CLAUDE_NAME)
    print(f"Claude pipelines: {json.dumps(claude)}")
    print(f"preferred_pipeline: {after['preferred_pipeline']}")
    assert len(claude) == 1
    pipeline = claude[0]
    assert proc.stdout.strip() == pipeline["id"]
    assert pipeline["conversation_engine"] == CLAUDE_ENGINE
    assert pipeline["prefer_local_intents"] is True
    for field in SHARED_FIELDS:
        assert pipeline[field] == local_before[0][field], field
    assert after["preferred_pipeline"] == pipeline["id"]

    # Only Claude may have been created or changed; no other pipeline appeared.
    ids_before = sorted(p["id"] for p in before["pipelines"])
    ids_after = sorted(p["id"] for p in after["pipelines"])
    assert ids_after in (ids_before, sorted([*ids_before, pipeline["id"]]))
    others_before = [p for p in before["pipelines"] if p["id"] != pipeline["id"]]
    others_after = [p for p in after["pipelines"] if p["id"] != pipeline["id"]]
    assert others_after == others_before


@pytest.mark.stack
def test_local_unchanged_after_claude(ha):
    """The checks of V1's ``assert_local_unchanged`` (tests/gate/test_v1_voice.py)."""
    local = _named_local(_pipelines(ha))
    assert len(local) == 1, f"expected one {PIPELINE_NAME!r} pipeline, got {len(local)}"
    assert local[0]["conversation_engine"] == CONVERSATION_ENGINE
    engines = _enabled_wyoming_engines(ha)
    assert local[0]["stt_engine"] == engines["stt"]
    assert local[0]["tts_engine"] == engines["tts"]
    assert local[0]["prefer_local_intents"] is False


@pytest.mark.stack
def test_default_invocation_leaves_claude_preferred(ha):
    before = _pipelines(ha)
    claude = _named(before, CLAUDE_NAME)
    local = _named_local(before)
    assert len(claude) == 1 and len(local) == 1, "runs after test_claude_pipeline_created_and_preferred"
    assert before["preferred_pipeline"] == claude[0]["id"]

    proc = _run_script()
    assert proc.returncode == 0
    assert proc.stdout.strip() == local[0]["id"]
    assert not re.search(r"^(created|updated|preferred) ", proc.stderr, re.MULTILINE)
    assert _pipelines(ha) == before

    proc = _run_script(*CLAUDE_ARGS)
    assert proc.returncode == 0
    assert proc.stdout.strip() == claude[0]["id"]
    assert not re.search(r"^(created|updated|preferred) ", proc.stderr, re.MULTILINE)
    assert _pipelines(ha) == before


async def _intent_run(client: HaClient, env: RedactedEnv, text: str) -> dict:
    """``assist_pipeline/run`` intent -> intent with ``text`` and no ``pipeline``; return result and events.

    The token is read here from ``env`` rather than passed in, so no failing
    frame's arguments carry it.
    """
    events: list[dict] = []
    result: dict | None = None
    async with connect(client.ws_url, max_size=WS_MAX_MESSAGE_BYTES) as ws:
        first = json.loads(await ws.recv())
        assert first.get("type") == "auth_required", f"first message type {first.get('type')!r}"
        await ws.send(json.dumps({"type": "auth", "access_token": require(env, "HA_TOKEN")}))
        reply = json.loads(await ws.recv())
        assert reply.get("type") == "auth_ok", f"auth reply type {reply.get('type')!r}"
        await ws.send(
            json.dumps(
                {
                    "id": 1,
                    "type": "assist_pipeline/run",
                    "start_stage": "intent",
                    "end_stage": "intent",
                    "input": {"text": text},
                }
            )
        )
        while True:
            message = json.loads(await ws.recv())
            if message.get("id") != 1:
                continue
            if message.get("type") == "result":
                result = message
                if not message.get("success"):
                    return {"result": result, "events": events}
            elif message.get("type") == "event":
                events.append(message["event"])
                if message["event"]["type"] == "run-end":
                    return {"result": result, "events": events}


def _text_run(client: HaClient, env: RedactedEnv, text: str) -> dict:
    try:
        run = asyncio.run(asyncio.wait_for(_intent_run(client, env, text), RUN_TIMEOUT_SECONDS))
    except (OSError, WebSocketException) as err:
        # The chain is dropped: a failed send() holds the auth message.
        raise RuntimeError(f"{client.ws_url} assist_pipeline/run: {type(err).__name__}: {err}") from None
    print(f"{text!r} result: {json.dumps(run['result'])}")
    for event in run["events"]:
        print(f"{text!r} event: {json.dumps(event)}")
    return run


def _one(events: list[dict], kind: str) -> dict:
    found = [e for e in events if e["type"] == kind]
    assert len(found) == 1, f"expected one {kind!r} event, got {len(found)}"
    return found[0]


def _claude_run(ha: HaClient, env: RedactedEnv, text: str) -> tuple[dict, dict]:
    """Run ``text`` on the preferred pipeline, require it to be ``Claude``; return (intent-start, intent-end) data."""
    listing = _pipelines(ha)
    claude = _named(listing, CLAUDE_NAME)
    assert len(claude) == 1 and listing["preferred_pipeline"] == claude[0]["id"], "Claude must be preferred"
    run = _text_run(ha, env, text)
    assert run["result"] is not None and run["result"]["success"] is True
    events = run["events"]
    assert not [e for e in events if e["type"] == "error"]
    assert _one(events, "run-start")["data"]["pipeline"] == claude[0]["id"]
    assert events[-1]["type"] == "run-end"
    start = _one(events, "intent-start")["data"]
    assert start["engine"] == CLAUDE_ENGINE
    assert start["prefer_local_intents"] is True
    return start, _one(events, "intent-end")["data"]


@pytest.mark.stack
def test_claude_pipeline_answers_time_locally(ha, redacted_env):
    _, end = _claude_run(ha, redacted_env, "what time is it")
    assert end["processed_locally"] is True
    response = end["intent_output"]["response"]
    assert response["response_type"] == "action_done"
    assert re.search(r"\d", response["speech"]["plain"]["speech"])


@pytest.mark.stack
def test_claude_pipeline_sends_capital_of_france_to_claude(ha, redacted_env):
    _, end = _claude_run(ha, redacted_env, "what is the capital of France")
    assert end["processed_locally"] is False
    response = end["intent_output"]["response"]
    assert response["response_type"] != "error"
    assert "Paris" in response["speech"]["plain"]["speech"]


def _converse(client: HaClient, text: str) -> dict:
    result = client.post("/api/conversation/process", {"text": text})
    print(f"{text!r} -> {json.dumps(result)}")
    return result["response"]


@pytest.mark.stack
def test_text_conversation_answers_time(ha):
    response = _converse(ha, "what time is it")
    assert response["response_type"] == "action_done"
    assert "time" in response["speech_slots"]
    assert re.search(r"\d", response["speech"]["plain"]["speech"])


@pytest.mark.stack
def test_unknown_entity_is_error_response(ha):
    response = _converse(ha, "turn on the kitchen light")
    assert response["response_type"] == "error"


# --- stub HA (no stack) -------------------------------------------------------

STUB_TOKEN = "stub-token"
GOOGLE_TTS = {"entity_id": "tts.google_translate_en_com", "platform": "google_translate", "config_entry_id": "g"}
CLOUD_STT = {"entity_id": "stt.cloud", "platform": "cloud", "config_entry_id": "c"}
WYOMING_STT = {"entity_id": "stt.faster_whisper", "platform": "wyoming", "config_entry_id": "w1"}
WYOMING_TTS = {"entity_id": "tts.piper", "platform": "wyoming", "config_entry_id": "w2"}
WYOMING_TTS_2 = {"entity_id": "tts.piper_2", "platform": "wyoming", "config_entry_id": "w3"}
WYOMING_TTS_DISABLED = {
    "entity_id": "tts.piper_old",
    "platform": "wyoming",
    "config_entry_id": "w4",
    "disabled_by": "user",
}
LIGHT = {"entity_id": "light.kitchen", "platform": "wyoming", "config_entry_id": "w1"}
ANTHROPIC_CONVERSATION = {"entity_id": "conversation.claude_conversation", "platform": "anthropic", "config_entry_id": "a"}
ANTHROPIC_CONVERSATION_2 = {"entity_id": "conversation.claude_second", "platform": "anthropic", "config_entry_id": "a"}
ANTHROPIC_CONVERSATION_DISABLED = {
    "entity_id": "conversation.claude_old",
    "platform": "anthropic",
    "config_entry_id": "a",
    "disabled_by": "user",
}
ANTHROPIC_AI_TASK = {"entity_id": "ai_task.claude_ai_task", "platform": "anthropic", "config_entry_id": "a"}
GOOGLE_CONVERSATION = {
    "entity_id": "conversation.google_ai_conversation",
    "platform": "google_generative_ai_conversation",
    "config_entry_id": "g2",
}
OLLAMA_CONVERSATION = {"entity_id": "conversation.ollama", "platform": "ollama", "config_entry_id": "o"}
ENGINES = [WYOMING_STT, WYOMING_TTS, GOOGLE_TTS, CLOUD_STT]


class StubHa:
    """Minimal HA WebSocket endpoint that records every command it receives."""

    def __init__(
        self,
        registry: list[dict],
        voices: list[str],
        pipelines: list[dict] | None = None,
        voices_not_found: int = 0,
        preferred: str = "default",
    ):
        self.registry = registry
        self.voices = voices
        self.pipelines = pipelines or []
        self.preferred = preferred
        # Answer tts/engine/voices with not_found this many times first, as HA
        # does while a new Wyoming entry's TTS platform is still loading.
        self.voices_not_found = voices_not_found
        self.received: list[dict] = []
        self.port: int | None = None
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._stop: asyncio.Future | None = None
        self._error: Exception | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _result(self, message: dict) -> object:
        kind = message["type"]
        if kind == REGISTRY_LIST:
            return self.registry
        if kind == "assist_pipeline/pipeline/list":
            return {"pipelines": self.pipelines, "preferred_pipeline": self.preferred}
        if kind == "tts/engine/voices":
            return {"voices": [{"voice_id": v, "name": v} for v in self.voices]}
        if kind == CREATE:
            fields = {k: v for k, v in message.items() if k not in ("id", "type")}
            return {**fields, "id": "stub-pipeline-id"}
        return None

    async def _handler(self, ws) -> None:
        await ws.send(json.dumps({"type": "auth_required", "ha_version": "stub"}))
        auth = json.loads(await ws.recv())
        if auth.get("access_token") != STUB_TOKEN:
            await ws.send(json.dumps({"type": "auth_invalid", "message": "bad"}))
            return
        await ws.send(json.dumps({"type": "auth_ok", "ha_version": "stub"}))
        async for raw in ws:
            message = json.loads(raw)
            self.received.append(message)
            if message["type"] == "tts/engine/voices" and self.voices_not_found > 0:
                self.voices_not_found -= 1
                error = {"code": "not_found", "message": f"tts engine {message['engine_id']} not found"}
                reply = {"id": message["id"], "type": "result", "success": False, "error": error}
            else:
                reply = {"id": message["id"], "type": "result", "success": True, "result": self._result(message)}
            await ws.send(json.dumps(reply))

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._serve())
        except Exception as err:  # noqa: BLE001 - recorded and re-raised in __enter__ / __exit__
            self._error = err
            self._ready.set()
        finally:
            self._loop.close()

    async def _serve(self) -> None:
        self._stop = self._loop.create_future()
        async with serve(self._handler, "127.0.0.1", 0) as server:
            self.port = server.sockets[0].getsockname()[1]
            self._ready.set()
            await self._stop

    def __enter__(self) -> Self:
        self._thread.start()
        assert self._ready.wait(10), "stub did not start within 10 s"
        if self._error is not None:
            raise RuntimeError(f"stub failed to start: {self._error!r}")
        return self

    def __exit__(self, *exc) -> None:
        self._loop.call_soon_threadsafe(self._stop.set_result, None)
        self._thread.join(10)
        assert not self._thread.is_alive(), "stub did not stop within 10 s"
        if self._error is not None:
            raise RuntimeError(f"stub failed: {self._error!r}")

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def types(self) -> list[str]:
        return [message["type"] for message in self.received]


class ProcessEnv(dict):
    """A copy of ``os.environ`` whose ``repr`` names only the keys."""

    def __repr__(self) -> str:
        return f"ProcessEnv(keys={sorted(self)!r})"


@pytest.fixture
def stub_env(tmp_path) -> ProcessEnv:
    """A process environment whose data root holds a token-free ``.env``."""
    (tmp_path / ".env").write_text("HA_URL=http://127.0.0.1:1\nHA_TOKEN=\nPIPER_VOICE=en_US-lessac-medium\n")
    env = ProcessEnv({k: v for k, v in os.environ.items() if k not in ("HA_URL", "HA_TOKEN", "PIPER_VOICE")})
    env["HOME_AI_DATA"] = str(tmp_path)
    return env


@pytest.mark.parametrize(
    "registry",
    [
        pytest.param([GOOGLE_TTS, CLOUD_STT], id="no-wyoming-entities"),
        pytest.param([WYOMING_STT, GOOGLE_TTS, LIGHT], id="wyoming-stt-only-google-tts"),
        pytest.param([WYOMING_TTS, GOOGLE_TTS, CLOUD_STT], id="wyoming-tts-only"),
        pytest.param([WYOMING_STT, WYOMING_TTS, WYOMING_TTS_2, GOOGLE_TTS], id="two-wyoming-tts"),
        pytest.param([WYOMING_STT, WYOMING_TTS_DISABLED, GOOGLE_TTS], id="wyoming-tts-disabled"),
    ],
)
def test_script_fails_when_engines_missing(stub_env, registry):
    with StubHa(registry, voices=["en_US-lessac-medium"]) as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub received: {stub.types}")

    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "SelectionError" in proc.stderr
    assert STUB_TOKEN not in proc.stdout + proc.stderr
    # The stub was reached and asked for the registry, so the non-zero exit is
    # the selection failing, not a transport error.
    assert REGISTRY_LIST in stub.types
    assert CREATE not in stub.types
    assert not [t for t in stub.types if t.startswith("assist_pipeline/")]


def test_stub_records_create_when_engines_present(stub_env):
    """Control for the negative: the same stub does see ``pipeline/create`` when
    exactly one Wyoming STT and TTS exist, so its absence above is meaningful."""
    registry = [WYOMING_STT, WYOMING_TTS, WYOMING_TTS_DISABLED, GOOGLE_TTS, CLOUD_STT]
    with StubHa(registry, voices=["en_US-lessac-medium"]) as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub received: {stub.types}")

    assert proc.returncode == 0
    assert STUB_TOKEN not in proc.stdout + proc.stderr
    assert proc.stdout.strip() == "stub-pipeline-id"
    creates = [m for m in stub.received if m["type"] == CREATE]
    assert len(creates) == 1
    assert creates[0]["stt_engine"] == "stt.faster_whisper"
    assert creates[0]["tts_engine"] == "tts.piper"
    assert creates[0]["name"] == PIPELINE_NAME
    assert creates[0]["conversation_engine"] == CONVERSATION_ENGINE
    assert creates[0]["prefer_local_intents"] is False
    # Preferred is set only with --set-preferred.
    assert SET_PREFERRED not in stub.types


def test_existing_local_is_updated_in_place(stub_env):
    """A drifted ``Local`` is updated, not duplicated, and keeps ``prefer_local_intents``."""
    drifted = {
        "id": "existing-local",
        "name": PIPELINE_NAME,
        "language": "en",
        "conversation_engine": CONVERSATION_ENGINE,
        "conversation_language": "en",
        "stt_engine": "stt.faster_whisper",
        "stt_language": "en",
        "tts_engine": "tts.google_translate_en_com",
        "tts_language": "en",
        "tts_voice": None,
        "wake_word_entity": None,
        "wake_word_id": None,
        "prefer_local_intents": True,
    }
    other = {**drifted, "id": "default", "name": "Home Assistant"}
    registry = [WYOMING_STT, WYOMING_TTS, GOOGLE_TTS]
    with StubHa(registry, voices=["en_US-lessac-medium"], pipelines=[other, drifted]) as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub received: {stub.types}")

    assert proc.returncode == 0
    assert proc.stdout.strip() == "existing-local"
    assert CREATE not in stub.types
    updates = [m for m in stub.received if m["type"] == "assist_pipeline/pipeline/update"]
    assert len(updates) == 1
    assert updates[0]["pipeline_id"] == "existing-local"
    assert updates[0]["tts_engine"] == "tts.piper"
    assert updates[0]["tts_language"] == "en_US"
    assert updates[0]["tts_voice"] == "en_US-lessac-medium"
    assert updates[0]["prefer_local_intents"] is True
    assert SET_PREFERRED not in stub.types


def test_script_waits_for_tts_engine_to_load(stub_env):
    """``tts/engine/voices`` answering ``not_found`` for a moment is waited out, then used."""
    registry = [WYOMING_STT, WYOMING_TTS]
    with StubHa(registry, voices=["en_US-lessac-medium"], voices_not_found=2) as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub received: {stub.types}")

    assert proc.returncode == 0
    assert stub.types.count("tts/engine/voices") == 3
    assert CREATE in stub.types


def test_script_fails_when_voice_missing(stub_env):
    registry = [WYOMING_STT, WYOMING_TTS]
    with StubHa(registry, voices=["en_US-amy-low"]) as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub received: {stub.types}")

    assert proc.returncode != 0
    assert "en_US-lessac-medium" in proc.stderr
    assert not [t for t in stub.types if t.startswith("assist_pipeline/")]


def _pipeline(pipeline_id: str, name: str, engine: str = CONVERSATION_ENGINE, **extra) -> dict:
    """A pipeline as HA lists it, matching what the script wants for ``name`` and ``engine``."""
    return {
        "id": pipeline_id,
        "name": name,
        "language": "en",
        "conversation_engine": engine,
        "conversation_language": "en",
        "stt_engine": "stt.faster_whisper",
        "stt_language": "en",
        "tts_engine": "tts.piper",
        "tts_language": "en_US",
        "tts_voice": "en_US-lessac-medium",
        "wake_word_entity": None,
        "wake_word_id": None,
        "prefer_local_intents": False,
        **extra,
    }


def _run_stub(stub_env, registry: list[dict], *args: str, **stub_kwargs) -> tuple[subprocess.CompletedProcess, StubHa]:
    with StubHa(registry, voices=["en_US-lessac-medium"], **stub_kwargs) as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, *args, env=stub_env)
    print(f"stub received: {stub.types}")
    assert STUB_TOKEN not in proc.stdout + proc.stderr
    return proc, stub


def _sent(stub: StubHa, kind: str) -> list[dict]:
    return [m for m in stub.received if m["type"] == kind]


@pytest.mark.parametrize(
    "args",
    [
        pytest.param((), id="default"),
        pytest.param(("--name", CLAUDE_NAME, "--agent", "anthropic", "--prefer-local-intents"), id="claude"),
        pytest.param(("--no-prefer-local-intents",), id="no-prefer"),
    ],
)
@pytest.mark.parametrize("existing", [False, True], ids=["new", "existing"])
def test_preferred_untouched_without_set_preferred(stub_env, args, existing):
    name = CLAUDE_NAME if CLAUDE_NAME in args else PIPELINE_NAME
    pipelines = [_pipeline("other", "Home Assistant"), _pipeline("mine", name, "conversation.somewhere_else")]
    proc, stub = _run_stub(
        stub_env, [*ENGINES, ANTHROPIC_CONVERSATION], *args, pipelines=pipelines if existing else [pipelines[0]]
    )

    assert proc.returncode == 0
    assert (CREATE in stub.types) is not existing
    assert (UPDATE in stub.types) is existing
    assert SET_PREFERRED not in stub.types
    assert not re.search(r"^preferred ", proc.stderr, re.MULTILINE)


def test_set_preferred_prefers_the_named_pipeline(stub_env):
    pipelines = [_pipeline("local-id", PIPELINE_NAME)]
    proc, stub = _run_stub(
        stub_env, [*ENGINES, ANTHROPIC_CONVERSATION], *CLAUDE_ARGS, pipelines=pipelines, preferred="local-id"
    )

    assert proc.returncode == 0
    assert proc.stdout.strip() == "stub-pipeline-id"
    creates = _sent(stub, CREATE)
    assert len(creates) == 1
    assert creates[0]["name"] == CLAUDE_NAME
    assert creates[0]["conversation_engine"] == "conversation.claude_conversation"
    assert creates[0]["prefer_local_intents"] is True
    assert creates[0]["stt_engine"] == "stt.faster_whisper"
    assert creates[0]["tts_engine"] == "tts.piper"
    assert [m["pipeline_id"] for m in _sent(stub, SET_PREFERRED)] == ["stub-pipeline-id"]
    # Local is not touched by the Claude invocation.
    assert UPDATE not in stub.types


def test_set_preferred_is_not_resent_when_already_preferred(stub_env):
    claude = _pipeline("claude-id", CLAUDE_NAME, "conversation.claude_conversation", prefer_local_intents=True)
    pipelines = [_pipeline("local-id", PIPELINE_NAME), claude]
    proc, stub = _run_stub(
        stub_env, [*ENGINES, ANTHROPIC_CONVERSATION], *CLAUDE_ARGS, pipelines=pipelines, preferred="claude-id"
    )

    assert proc.returncode == 0
    assert proc.stdout.strip() == "claude-id"
    assert [t for t in stub.types if t.startswith("assist_pipeline/")] == ["assist_pipeline/pipeline/list"]


def test_claude_invocation_updates_only_claude(stub_env):
    """A drifted ``Claude`` is updated in place; ``Local`` (also drifted) is not sent anything."""
    local = _pipeline("local-id", PIPELINE_NAME, tts_engine="tts.google_translate_en_com")
    claude = _pipeline("claude-id", CLAUDE_NAME, CONVERSATION_ENGINE)
    proc, stub = _run_stub(
        stub_env, [*ENGINES, ANTHROPIC_CONVERSATION], *CLAUDE_ARGS, pipelines=[local, claude], preferred="local-id"
    )

    assert proc.returncode == 0
    assert CREATE not in stub.types
    updates = _sent(stub, UPDATE)
    assert [m["pipeline_id"] for m in updates] == ["claude-id"]
    assert updates[0]["conversation_engine"] == "conversation.claude_conversation"
    assert updates[0]["prefer_local_intents"] is True
    assert [m["pipeline_id"] for m in _sent(stub, SET_PREFERRED)] == ["claude-id"]


@pytest.mark.parametrize(
    "registry",
    [
        pytest.param(ENGINES, id="no-anthropic-entity"),
        pytest.param([*ENGINES, ANTHROPIC_AI_TASK], id="anthropic-ai-task-only"),
        pytest.param([*ENGINES, GOOGLE_CONVERSATION, OLLAMA_CONVERSATION], id="other-platform-conversations"),
        pytest.param([*ENGINES, ANTHROPIC_CONVERSATION, ANTHROPIC_CONVERSATION_2], id="two-anthropic-conversations"),
        pytest.param([*ENGINES, ANTHROPIC_CONVERSATION_DISABLED], id="anthropic-conversation-disabled"),
    ],
)
def test_anthropic_agent_missing_fails_and_creates_nothing(stub_env, registry):
    proc, stub = _run_stub(stub_env, registry, *CLAUDE_ARGS)

    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "SelectionError" in proc.stderr
    assert "anthropic" in proc.stderr
    # The registry was read, so the exit is the selection failing, not a transport error.
    assert REGISTRY_LIST in stub.types
    assert not [t for t in stub.types if t.startswith("assist_pipeline/")]


def test_anthropic_agent_ignores_other_platforms(stub_env):
    registry = [
        *ENGINES,
        GOOGLE_CONVERSATION,
        OLLAMA_CONVERSATION,
        ANTHROPIC_AI_TASK,
        ANTHROPIC_CONVERSATION_DISABLED,
        ANTHROPIC_CONVERSATION,
    ]
    proc, stub = _run_stub(stub_env, registry, *CLAUDE_ARGS)

    assert proc.returncode == 0
    creates = _sent(stub, CREATE)
    assert len(creates) == 1
    assert creates[0]["conversation_engine"] == "conversation.claude_conversation"
    assert creates[0]["tts_engine"] == "tts.piper"


@pytest.mark.parametrize(
    ("flag", "want"),
    [
        pytest.param((), False, id="absent"),
        pytest.param(("--prefer-local-intents",), True, id="prefer"),
        pytest.param(("--no-prefer-local-intents",), False, id="no-prefer"),
    ],
)
def test_new_pipeline_prefer_local_intents(stub_env, flag, want):
    proc, stub = _run_stub(stub_env, ENGINES, *flag)

    assert proc.returncode == 0
    creates = _sent(stub, CREATE)
    assert len(creates) == 1
    assert creates[0]["prefer_local_intents"] is want


@pytest.mark.parametrize(
    ("stored", "flag", "update"),
    [
        pytest.param(True, (), None, id="true-absent-kept"),
        pytest.param(False, (), None, id="false-absent-kept"),
        pytest.param("missing", (), None, id="missing-absent-kept"),
        pytest.param(True, ("--prefer-local-intents",), None, id="true-prefer-unchanged"),
        pytest.param(False, ("--no-prefer-local-intents",), None, id="false-no-prefer-unchanged"),
        pytest.param(True, ("--no-prefer-local-intents",), False, id="true-no-prefer-updated"),
        pytest.param(False, ("--prefer-local-intents",), True, id="false-prefer-updated"),
        pytest.param("missing", ("--prefer-local-intents",), True, id="missing-prefer-updated"),
    ],
)
def test_existing_pipeline_prefer_local_intents_tri_state(stub_env, stored, flag, update):
    """Absent keeps the stored value; a flag that differs is drift and is written; one that matches is not."""
    existing = _pipeline("local-id", PIPELINE_NAME)
    if stored == "missing":
        del existing["prefer_local_intents"]
    else:
        existing["prefer_local_intents"] = stored
    proc, stub = _run_stub(stub_env, ENGINES, *flag, pipelines=[existing])

    assert proc.returncode == 0
    assert proc.stdout.strip() == "local-id"
    assert CREATE not in stub.types
    updates = _sent(stub, UPDATE)
    if update is None:
        assert updates == []
        assert re.search(r"^exists local-id$", proc.stderr, re.MULTILINE)
    else:
        assert len(updates) == 1
        assert updates[0]["prefer_local_intents"] is update
        assert "prefer_local_intents" in proc.stderr


def test_unknown_agent_is_rejected(stub_env):
    proc, stub = _run_stub(stub_env, [*ENGINES, GOOGLE_CONVERSATION], "--agent", "google_generative_ai_conversation")

    assert proc.returncode == 2
    assert "invalid choice" in proc.stderr
    assert stub.received == []


def test_set_preferred_with_default_name_prefers_local(stub_env):
    pipelines = [_pipeline("local-id", PIPELINE_NAME), _pipeline("claude-id", CLAUDE_NAME)]
    proc, stub = _run_stub(stub_env, ENGINES, "--set-preferred", pipelines=pipelines, preferred="claude-id")

    assert proc.returncode == 0
    assert proc.stdout.strip() == "local-id"
    assert UPDATE not in stub.types
    assert [m["pipeline_id"] for m in _sent(stub, SET_PREFERRED)] == ["local-id"]
