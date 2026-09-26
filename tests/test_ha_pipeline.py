"""The ``Local`` Assist pipeline, created by ``scripts/ha_create_pipeline.py``.

The ``stack`` tests run against the singleton HA and build on each other in
file order: the first runs the script, the second runs it again. The pipeline
is left in place and preferred; nothing here deletes or edits any pipeline.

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
from websockets.asyncio.server import serve

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
SCRIPT = REPO_ROOT / "scripts" / "ha_create_pipeline.py"
SCRIPT_TIMEOUT_SECONDS = 120
PIPELINE_NAME = "Local"
CONVERSATION_ENGINE = "conversation.home_assistant"
CREATE = "assist_pipeline/pipeline/create"
REGISTRY_LIST = "config/entity_registry/list"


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


def _named_local(listing: dict) -> list[dict]:
    return [p for p in listing["pipelines"] if p["name"] == PIPELINE_NAME]


def _wyoming_entity_ids(client: HaClient) -> set[str]:
    registry = asyncio.run(client.ws_call(REGISTRY_LIST))
    return {
        item["entity_id"]
        for item in registry
        if item["platform"] == "wyoming" and item["entity_id"].split(".", 1)[0] in ("stt", "tts")
    }


@pytest.mark.stack
def test_local_pipeline_exists_with_wyoming_engines(ha, piper_voice):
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
    assert listing["preferred_pipeline"] == pipeline["id"]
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
    before = _named_local(_pipelines(ha))
    assert len(before) == 1, "runs after test_local_pipeline_exists_with_wyoming_engines, which creates Local"

    proc = _run_script()
    assert proc.returncode == 0

    listing = _pipelines(ha)
    after = _named_local(listing)
    assert len(after) == 1
    assert after == before
    assert proc.stdout.strip() == after[0]["id"]
    assert listing["preferred_pipeline"] == after[0]["id"]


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


class StubHa:
    """Minimal HA WebSocket endpoint that records every command it receives."""

    def __init__(
        self,
        registry: list[dict],
        voices: list[str],
        pipelines: list[dict] | None = None,
        voices_not_found: int = 0,
    ):
        self.registry = registry
        self.voices = voices
        self.pipelines = pipelines or []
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
            return {"pipelines": self.pipelines, "preferred_pipeline": "default"}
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
    assert "assist_pipeline/pipeline/set_preferred" in stub.types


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
    preferred = [m for m in stub.received if m["type"] == "assist_pipeline/pipeline/set_preferred"]
    assert [m["pipeline_id"] for m in preferred] == ["existing-local"]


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
