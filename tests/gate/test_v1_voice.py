"""V1 gate: speech -> Home Assistant -> speech over the WebSocket API, three negatives.

One ordered sequence against the host-wide singleton stack:

    make down -> make up -> readiness (four services, HA /api/ 401 without a
    token, the `Local` pipeline listed) -> both setup scripts re-run and create
    nothing, with a wait for the Wyoming STT and TTS entities before the
    pipeline script -> positive run (what-time-is-it.wav through `Local`, stt -> tts)
    -> TTS URL fetched (MP3) -> decoded by the HA container's ffmpeg -> Whisper
    transcribes it -> negative 1 (run on an unauthenticated socket) ->
    negative 2 (unknown pipeline id) -> negative 3 (kitchen-light.wav: error
    response, still spoken) -> `Local` unchanged

`Local` unchanged means: exactly one pipeline is named `Local`, its
`conversation_engine` is `conversation.home_assistant`, its `stt_engine` and
`tts_engine` are the one enabled `stt.*` and `tts.*` entity whose entity-registry
`platform` is `wyoming` (each with a state that is not `unavailable`), and its
`prefer_local_intents` is false. Which pipeline is preferred is not asserted:
V1's runs pass `Local`'s id explicitly.

The stack is left running at the end. Readiness is a bounded poll; once it is
reached every assertion is made once, with no retry. Assertions are on
transcripts and response shapes, never on audio length (Piper's output length
varies run to run).

Verified against home-assistant/core tag 2026.9.3
(commit 6de5eb18cd4502f94af44cfff3a02250d88716ed), homeassistant/components/:
- assist_pipeline/websocket_api.py:66-123: `assist_pipeline/run` takes
  `start_stage`, `end_stage`, `input`, `pipeline`, `conversation_id`,
  `device_id`, `timeout`; the `stt` stage requires `input.sample_rate`. There is
  no `tts_audio_output` key (the base schema forbids extra keys,
  websocket_api/messages.py:36, decorators.py:153-158), so this gate sends none.
- assist_pipeline/websocket_api.py:131-140: an unknown `pipeline` id is a
  `result` with `success: false`, code `pipeline-not-found`, before any run.
- assist_pipeline/websocket_api.py:170-196, 231-234 and websocket_api/http.py:
  503-509: `run-start` carries `runner_data.stt_binary_handler_id`; a binary
  frame is that one byte followed by 16 kHz 16-bit mono PCM; an empty payload
  ends the audio.
- assist_pipeline/pipeline.py:385-401 (event types), :992-994 (`stt-end`
  `stt_output.text`), :1338-1341 (`intent-end` `intent_output` = conversation
  result), :1475-1483 (`tts-end` `tts_output.url` and `mime_type`), :686-690
  (`run-end`), :1821-1835 (`error`, then `run-end` in `finally`).
- tts/__init__.py:107, 883-889: the stream format defaults to `mp3`,
  `audio/mpeg`; tts/__init__.py:1321-1350: `/api/tts_proxy/{token}` has
  `requires_auth = False`.
- websocket_api/auth.py:85-94: a first message that is not `auth` is answered
  with `auth_invalid` and the connection is closed.

Why the pipeline script needs its own wait (same tag, homeassistant/):
- components/wyoming/__init__.py:45-48 and wyoming/data.py:13-17, 101-133: an
  entry's setup Describes its server (up to 4 tries, 2 s apart) and raises
  ConfigEntryNotReady if none answers.
- config_entries.py:839-880: that entry goes to setup_retry with a
  `2**tries * 5` s backoff (capped at 600 s); before RUNNING the retry waits for
  EVENT_HOMEASSISTANT_STARTED, which core.py:560-562 fires with RUNNING.
- helpers/entity_registry.py:443-468, 2704-2718: at start every registered
  entity without a state gets `unavailable` with `restored: true`, so
  `tts.piper` is in the registry while its engine is not loaded.
- components/tts/__init__.py:1487-1495: `tts/engine/voices` answers
  `not_found` ("tts engine tts.piper not found") until the entity loads; the
  pipeline script waits 30 s for that and then exits non-zero.
So RUNNING, HA's 401, the `Local` listing and a Piper Describe from the host can
all hold while the Piper entry sits in a backoff longer than 30 s.
`wait_engines` polls until the selected entities are not `unavailable`.

The token is read once, held in `_Secret` (whose `repr` is redacted) and never
passed as a bare argument, printed, or put in an assertion message: pytest
prints the arguments of failing frames. Transport errors are re-raised
`from None`, as `helpers/ha_client.py` does, because the frames of a failed
`send()` hold the `auth` message.
"""

import asyncio
import json
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
import requests
from helpers.audio import read_wav
from helpers.env import Env, require
from helpers.ha_client import HaClient
from helpers.wyoming_client import transcribe
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, WebSocketException
from wyoming.client import AsyncTcpClient
from wyoming.info import Describe, Info

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures"
TIME_WAV = FIXTURES / "what-time-is-it.wav"
KITCHEN_WAV = FIXTURES / "kitchen-light.wav"
ADD_WYOMING = REPO_ROOT / "scripts" / "ha_add_wyoming.py"
CREATE_PIPELINE = REPO_ROOT / "scripts" / "ha_create_pipeline.py"

HOST = "127.0.0.1"
HA_PORT = 8123
WHISPER_PORT = 10300
PIPER_PORT = 10200
OLLAMA_PORT = 11434
PORTS = (HA_PORT, WHISPER_PORT, PIPER_PORT, OLLAMA_PORT)
HA_URL = f"http://localhost:{HA_PORT}"
WS_URL = f"ws://localhost:{HA_PORT}/api/websocket"
OLLAMA_URL = f"http://localhost:{OLLAMA_PORT}"
# Required, not expected: the expected set is every container_name in the compose config.
REQUIRED_CONTAINERS = {"homeassistant", "wyoming-whisper", "wyoming-piper", "ollama"}

PIPELINE_NAME = "Local"
CONVERSATION_ENGINE = "conversation.home_assistant"
ENGINE_PLATFORM = "wyoming"
UNKNOWN_PIPELINE = "does-not-exist"
SAMPLE_RATE = 16_000
CHUNK_BYTES = 2048

UP_TIMEOUT = 300
DOWN_TIMEOUT = 300
READINESS_TIMEOUT = 300
POLL_INTERVAL = 5
HTTP_TIMEOUT = 10
WYOMING_TIMEOUT = 10
SCRIPT_TIMEOUT = 120
RUN_TIMEOUT = 120
NO_RUN_WAIT = 3.0
DECODE_TIMEOUT = 60
WS_MAX_MESSAGE_BYTES = 16 * 1024 * 1024

# The HA container's own ffmpeg (the one HA uses for TTS conversion), stdin to
# stdout: MP3 in, 16 kHz mono 16-bit WAV out. No fallback: a failure fails the gate.
FFMPEG_DECODE = [
    "docker", "exec", "-i", "homeassistant",
    "ffmpeg", "-hide_banner", "-loglevel", "error",
    "-f", "mp3", "-i", "pipe:0",
    "-ar", "16000", "-ac", "1", "-sample_fmt", "s16",
    "-f", "wav", "pipe:1",
]


def log(message: str) -> None:
    print(f"[v1-gate] {message}", flush=True)


class _Secret:
    """Holds the token; ``repr`` and ``str`` never show it."""

    def __init__(self, value: str):
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "<redacted>"

    __str__ = __repr__


class RedactedEnv(Env):
    """``Env`` whose ``repr`` names only the keys, so a failing frame cannot print a value."""

    def __repr__(self) -> str:
        return f"RedactedEnv(path={str(self.path)!r}, keys={sorted(self)!r})"


class GateTransportError(RuntimeError):
    """A WebSocket transport failure, raised without the chain that holds the auth message."""


@pytest.fixture(scope="module")
def redacted_env(env) -> RedactedEnv:
    return RedactedEnv(env, env.path)


@pytest.fixture(scope="module")
def token(redacted_env) -> _Secret:
    return _Secret(require(redacted_env, "HA_TOKEN"))


# --- process helpers (mirroring tests/gate/test_v0_stack.py) -----------------


def run(command: list[str], timeout: float) -> subprocess.CompletedProcess:
    """Run a command from the repo root; fail the gate on a non-zero exit."""
    started = time.monotonic()
    result = subprocess.run(
        command, cwd=REPO_ROOT, check=False, capture_output=True, text=True, timeout=timeout
    )
    log(f"{' '.join(command)} exited {result.returncode} in {time.monotonic() - started:.1f}s")
    assert result.returncode == 0, (
        f"{command} exited {result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    return result


def make(target: str, timeout: float) -> float:
    started = time.monotonic()
    run(["make", target], timeout)
    return time.monotonic() - started


def run_script(script: Path) -> subprocess.CompletedProcess:
    """Run a setup script with the venv's Python; it reads the token from .env itself."""
    result = run([sys.executable, str(script)], SCRIPT_TIMEOUT)
    log(f"{script.name} stdout: {result.stdout.strip()}")
    log(f"{script.name} stderr: {result.stderr.strip()}")
    return result


# --- WebSocket helpers ---------------------------------------------------------


async def _authenticate(ws: ClientConnection, token: _Secret) -> None:
    first = json.loads(await ws.recv())
    assert first.get("type") == "auth_required", f"expected auth_required, got {first.get('type')!r}"
    await ws.send(json.dumps({"type": "auth", "access_token": token.reveal()}))
    reply = json.loads(await ws.recv())
    assert reply.get("type") == "auth_ok", f"expected auth_ok, got type={reply.get('type')!r}"


async def _ws_command(token: _Secret, message: dict[str, Any]) -> Any:
    async with connect(WS_URL, max_size=WS_MAX_MESSAGE_BYTES) as ws:
        await _authenticate(ws, token)
        await ws.send(json.dumps({"id": 1, **message}))
        while True:
            reply = json.loads(await ws.recv())
            if reply.get("id") == 1 and reply.get("type") == "result":
                assert reply.get("success"), f"{message['type']}: {reply.get('error')}"
                return reply.get("result")


def ws_command(token: _Secret, message: dict[str, Any]) -> Any:
    try:
        return asyncio.run(asyncio.wait_for(_ws_command(token, message), HTTP_TIMEOUT * 3))
    except (OSError, WebSocketException) as err:
        raise GateTransportError(f"{WS_URL} {message['type']}: {type(err).__name__}: {err}") from None


def pipelines(token: _Secret) -> dict:
    return ws_command(token, {"type": "assist_pipeline/pipeline/list"})


def local_pipelines(listing: dict) -> list[dict]:
    return [p for p in listing["pipelines"] if p["name"] == PIPELINE_NAME]


def wyoming_candidates(token: _Secret) -> dict[str, list[str]]:
    """{"stt": [...], "tts": [...]}: enabled registry entities of platform ``wyoming``.

    The same selection ``scripts/ha_create_pipeline.py`` makes (``select_engines``).
    """
    registry = ws_command(token, {"type": "config/entity_registry/list"})
    found: dict[str, list[str]] = {"stt": [], "tts": []}
    for item in registry:
        domain = item["entity_id"].split(".", 1)[0]
        if domain in found and item.get("platform") == ENGINE_PLATFORM and item.get("disabled_by") is None:
            found[domain].append(item["entity_id"])
    return found


def wyoming_engines(token: _Secret, ha: HaClient) -> dict[str, str]:
    """Return {"stt": id, "tts": id}: the one enabled, live ``wyoming`` entity of each domain."""
    found = wyoming_candidates(token)
    assert all(len(ids) == 1 for ids in found.values()), (
        f"expected exactly one enabled {ENGINE_PLATFORM} stt.* and tts.* entity, found {found}"
    )
    engines = {domain: ids[0] for domain, ids in found.items()}
    for entity_id in engines.values():
        state = ha.get(f"/api/states/{entity_id}")["state"]
        assert state != "unavailable", f"{entity_id} is unavailable"
    return engines


def assert_local_unchanged(token: _Secret, ha: HaClient, listing: dict, local_id: str | None = None) -> dict:
    """Assert `Local` is still the offline pipeline (see the module docstring); return it."""
    found = local_pipelines(listing)
    assert len(found) == 1, f"expected one {PIPELINE_NAME!r} pipeline, got {len(found)}"
    local = found[0]
    if local_id is not None:
        assert local["id"] == local_id, f"{PIPELINE_NAME!r} id is {local['id']!r}, was {local_id!r}"
    assert local["conversation_engine"] == CONVERSATION_ENGINE, (
        f"{PIPELINE_NAME!r} conversation_engine is {local['conversation_engine']!r}, want {CONVERSATION_ENGINE!r}"
    )
    engines = wyoming_engines(token, ha)
    assert local["stt_engine"] == engines["stt"], (
        f"{PIPELINE_NAME!r} stt_engine is {local['stt_engine']!r}, want {engines['stt']!r}"
    )
    assert local["tts_engine"] == engines["tts"], (
        f"{PIPELINE_NAME!r} tts_engine is {local['tts_engine']!r}, want {engines['tts']!r}"
    )
    assert local["prefer_local_intents"] is False, (
        f"{PIPELINE_NAME!r} prefer_local_intents is {local['prefer_local_intents']!r}, want False"
    )
    return local


def wyoming_entry_ids(ha: HaClient) -> list[str]:
    entries = ha.get("/api/config/config_entries/entry?domain=wyoming")
    return sorted(entry["entry_id"] for entry in entries if entry["domain"] == "wyoming")


def fixture_pcm(path: Path) -> bytes:
    rate, channels, width, pcm = read_wav(path.read_bytes())
    assert (rate, channels, width) == (SAMPLE_RATE, 1, 2), f"{path.name}: header {(rate, channels, width)}"
    return pcm


async def _pipeline_run(token: _Secret, pipeline_id: str | None, pcm: bytes) -> dict[str, Any]:
    """Run stt -> tts with ``pcm``; return the command result and every event in order.

    Stops at ``run-end``. If the command result is an error, returns right after
    waiting ``NO_RUN_WAIT`` seconds for any event that would show a run started.
    """
    message: dict[str, Any] = {
        "id": 1,
        "type": "assist_pipeline/run",
        "start_stage": "stt",
        "end_stage": "tts",
        "input": {"sample_rate": SAMPLE_RATE},
    }
    if pipeline_id is not None:
        message["pipeline"] = pipeline_id
    events: list[dict] = []
    async with connect(WS_URL, max_size=WS_MAX_MESSAGE_BYTES) as ws:
        await _authenticate(ws, token)
        await ws.send(json.dumps(message))
        result = json.loads(await ws.recv())
        assert result.get("id") == 1 and result.get("type") == "result", (
            f"first reply to assist_pipeline/run was not its result: {result}"
        )
        if not result.get("success"):
            try:
                late = json.loads(await asyncio.wait_for(ws.recv(), NO_RUN_WAIT))
                events.append(late["event"] if late.get("type") == "event" else late)
            except TimeoutError:
                pass
            return {"result": result, "events": events}

        handler_id: int | None = None
        sent_audio = False
        while True:
            reply = json.loads(await ws.recv())
            if reply.get("type") != "event" or reply.get("id") != 1:
                continue
            event = reply["event"]
            events.append(event)
            if event["type"] == "run-start" and not sent_audio:
                handler_id = event["data"]["runner_data"]["stt_binary_handler_id"]
                assert isinstance(handler_id, int) and 1 <= handler_id <= 255, (
                    f"stt_binary_handler_id {handler_id!r} is not a one-byte id"
                )
                prefix = bytes([handler_id])
                for offset in range(0, len(pcm), CHUNK_BYTES):
                    await ws.send(prefix + pcm[offset : offset + CHUNK_BYTES])
                await ws.send(prefix)  # empty payload: end of audio
                sent_audio = True
            if event["type"] == "run-end":
                return {"result": result, "events": events, "handler_id": handler_id}


def pipeline_run(token: _Secret, pipeline_id: str | None, pcm: bytes) -> dict[str, Any]:
    try:
        return asyncio.run(asyncio.wait_for(_pipeline_run(token, pipeline_id, pcm), RUN_TIMEOUT))
    except (OSError, WebSocketException) as err:
        raise GateTransportError(f"{WS_URL} assist_pipeline/run: {type(err).__name__}: {err}") from None


async def _unauthenticated_run() -> list[Any]:
    """Skip ``auth`` and send ``assist_pipeline/run`` first; return everything received until close."""
    received: list[Any] = []
    async with connect(WS_URL, max_size=WS_MAX_MESSAGE_BYTES) as ws:
        received.append(json.loads(await ws.recv()))
        await ws.send(
            json.dumps(
                {
                    "id": 1,
                    "type": "assist_pipeline/run",
                    "start_stage": "stt",
                    "end_stage": "tts",
                    "input": {"sample_rate": SAMPLE_RATE},
                }
            )
        )
        try:
            while True:
                received.append(json.loads(await ws.recv()))
        except ConnectionClosed:
            received.append("<closed>")
    return received


def unauthenticated_run() -> list[Any]:
    try:
        return asyncio.run(asyncio.wait_for(_unauthenticated_run(), RUN_TIMEOUT))
    except (OSError, WebSocketException) as err:
        raise GateTransportError(f"{WS_URL} unauthenticated run: {type(err).__name__}: {err}") from None


def by_type(events: list[dict], kind: str) -> list[dict]:
    return [event for event in events if event.get("type") == kind]


def one(events: list[dict], kind: str) -> dict:
    found = by_type(events, kind)
    assert len(found) == 1, f"expected exactly one {kind!r} event, got {len(found)}: {[e.get('type') for e in events]}"
    return found[0]


# --- readiness -----------------------------------------------------------------


def tcp_connects(port: int) -> bool:
    try:
        with socket.create_connection((HOST, port), timeout=HTTP_TIMEOUT):
            return True
    except OSError:
        return False


async def _describe(port: int) -> Info:
    client = AsyncTcpClient(HOST, port, connect_timeout=WYOMING_TIMEOUT, read_timeout=WYOMING_TIMEOUT)
    async with client:
        await client.write_event(Describe().event())
        while True:
            event = await client.read_event()
            if event is None:
                raise ConnectionError(f"{HOST}:{port} closed before sending info")
            if Info.is_type(event.type):
                return Info.from_event(event)


def readiness_probe(token: _Secret) -> dict[str, str]:
    """Return {probe: reason} for every probe not yet satisfied; empty when ready."""
    pending: dict[str, str] = {}
    for port in PORTS:
        if not tcp_connects(port):
            pending[f"tcp:{port}"] = "connect refused or timed out"
    try:
        status = requests.get(f"{HA_URL}/api/", timeout=HTTP_TIMEOUT, allow_redirects=False).status_code
        if status != 401:
            pending["ha:/api/ unauthenticated"] = f"status {status}, want 401"
    except requests.RequestException as error:
        pending["ha:/api/ unauthenticated"] = type(error).__name__
    try:
        status = requests.get(f"{OLLAMA_URL}/api/tags", timeout=HTTP_TIMEOUT).status_code
        if status != 200:
            pending["ollama:/api/tags"] = f"status {status}"
    except requests.RequestException as error:
        pending["ollama:/api/tags"] = type(error).__name__
    for name, port, attr in (("wyoming:whisper", WHISPER_PORT, "asr"), ("wyoming:piper", PIPER_PORT, "tts")):
        try:
            if not getattr(asyncio.run(_describe(port)), attr):
                pending[name] = f"info has an empty {attr} list"
        except (OSError, TimeoutError, ConnectionError) as error:
            pending[name] = type(error).__name__
    if "tcp:8123" not in pending:
        try:
            if len(local_pipelines(pipelines(token))) != 1:
                pending["ha:Local pipeline"] = "not listed exactly once"
        except (GateTransportError, AssertionError, json.JSONDecodeError) as error:
            pending["ha:Local pipeline"] = f"{type(error).__name__}: {error}"
    return pending


def wait_ready(token: _Secret) -> float:
    started = time.monotonic()
    deadline = started + READINESS_TIMEOUT
    pending = readiness_probe(token)
    while pending and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL)
        pending = readiness_probe(token)
    elapsed = time.monotonic() - started
    log(f"readiness {'reached' if not pending else 'NOT reached'} in {elapsed:.1f}s; pending={pending}")
    assert not pending, f"stack not ready within {READINESS_TIMEOUT}s: {pending}"
    return elapsed


def engines_probe(token: _Secret, ha: HaClient) -> tuple[dict[str, list[str]], dict[str, str]]:
    """Return (candidates, {probe: reason}) for the Wyoming STT and TTS engines; pending empty when live.

    Live means exactly one candidate per domain (the selection the pipeline
    script makes) whose state exists and is not ``unavailable``. A registered
    entity whose config entry has not loaded yet holds the ``unavailable``
    state the entity registry writes at start, flagged ``restored``.
    """
    try:
        found = wyoming_candidates(token)
    except (RuntimeError, AssertionError, json.JSONDecodeError) as error:
        return {}, {"ha:entity registry": f"{type(error).__name__}: {error}"}
    pending: dict[str, str] = {}
    for domain, ids in found.items():
        if len(ids) != 1:
            pending[f"{domain}.* {ENGINE_PLATFORM}"] = f"found {ids}, want exactly one"
            continue
        try:
            state = ha.get(f"/api/states/{ids[0]}")
        except RuntimeError as error:
            pending[ids[0]] = f"{type(error).__name__}: {error}"
            continue
        if state["state"] == "unavailable":
            restored = " (restored)" if state["attributes"].get("restored") else ""
            pending[ids[0]] = f"state 'unavailable'{restored}"
    return found, pending


def wait_engines(token: _Secret, ha: HaClient) -> dict[str, list[str]]:
    """Poll until the Wyoming STT and TTS entities the pipeline script selects are live.

    HA reaches RUNNING, and V1's readiness passes, while the Piper or Whisper
    config entry can still be in setup_retry (see the module docstring); the
    pipeline script then finds ``tts.piper`` in the registry but gets
    ``not_found`` for its engine. This wait bounds that; it does not retry the script.
    """
    started = time.monotonic()
    deadline = started + READINESS_TIMEOUT
    found, pending = engines_probe(token, ha)
    while pending and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL)
        found, pending = engines_probe(token, ha)
    elapsed = time.monotonic() - started
    log(f"wyoming engines {'live' if not pending else 'NOT live'} after {elapsed:.1f}s: "
        f"{found}; pending={pending}")
    assert not pending, f"wyoming stt/tts engines not live within {READINESS_TIMEOUT}s: {pending}"
    return found


def compose_containers(redacted_env: RedactedEnv) -> set[str]:
    """Every service's container_name from `docker compose --env-file <.env> config`.

    The config holds resolved .env values, so its output is never logged or put
    in a failure message. A service without container_name fails the gate, and
    so does a derived set that lacks any of REQUIRED_CONTAINERS.
    """
    result = subprocess.run(
        ["docker", "compose", "--env-file", str(redacted_env.path), "config", "--format", "json"],
        cwd=REPO_ROOT, check=False, capture_output=True, text=True, timeout=60,
    )
    code = result.returncode
    log(f"docker compose config exited {code}")
    assert code == 0, f"docker compose config exited {code}; output withheld (resolved .env values)"
    services = json.loads(result.stdout)["services"]
    missing = sorted(name for name, service in services.items() if not service.get("container_name"))
    assert not missing, f"compose services without container_name: {missing}"
    containers = {service["container_name"] for service in services.values()}
    absent = sorted(REQUIRED_CONTAINERS - containers)
    assert not absent, f"compose config lacks required containers {absent}; derived {sorted(containers)}"
    log(f"expected containers from compose config: {sorted(containers)}")
    return containers


def compose_states(redacted_env: RedactedEnv) -> dict[str, str]:
    result = run(
        ["docker", "compose", "--env-file", str(redacted_env.path), "ps", "--all", "--format", "json"],
        timeout=60,
    )
    text = result.stdout.strip()
    rows = json.loads(text) if text.startswith("[") else [json.loads(line) for line in text.splitlines() if line.strip()]
    return {row["Name"]: row["State"] for row in rows}


# --- the gate ------------------------------------------------------------------


@pytest.mark.gate
@pytest.mark.stack
def test_v1_voice_speech_to_ha_to_speech(redacted_env: RedactedEnv, token: _Secret) -> None:
    gate_started = time.monotonic()
    timings: dict[str, float] = {}

    def phase(name: str, started: float) -> None:
        timings[name] = time.monotonic() - started
        log(f"phase {name}: {timings[name]:.1f}s")

    whisper_host = require(redacted_env, "WYOMING_HOST")
    whisper_port = int(require(redacted_env, "WHISPER_PORT"))
    time_pcm = fixture_pcm(TIME_WAV)
    kitchen_pcm = fixture_pcm(KITCHEN_WAV)
    containers = compose_containers(redacted_env)

    # 1. Cold restart and readiness.
    started = time.monotonic()
    make("down", DOWN_TIMEOUT)
    phase("make down", started)
    listed = run(["docker", "ps", "-a", "--format", "{{.Names}}"], timeout=60).stdout.split()
    present = sorted(set(listed) & containers)
    assert not present, f"after make down, docker ps -a still lists {present}"
    started = time.monotonic()
    make("up", UP_TIMEOUT)
    phase("make up", started)
    started = time.monotonic()
    wait_ready(token)
    phase("readiness", started)
    states = compose_states(redacted_env)
    log(f"compose ps states={states}")
    assert set(states) == containers, f"compose ps lists {sorted(states)}, expected {sorted(containers)}"
    assert all(state == "running" for state in states.values()), f"not all running: {states}"

    # 2. Both setup scripts are idempotent against the restarted HA.
    started = time.monotonic()
    ha = HaClient.from_env(redacted_env)
    entries_before = wyoming_entry_ids(ha)
    listing_before = pipelines(token)
    local_before = local_pipelines(listing_before)
    assert len(local_before) == 1, f"expected one {PIPELINE_NAME!r} pipeline, got {len(local_before)}"
    local_id = local_before[0]["id"]
    log(f"before scripts: wyoming entries={entries_before}; pipelines="
        f"{sorted(p['id'] for p in listing_before['pipelines'])}; preferred={listing_before['preferred_pipeline']}")

    wyoming = run_script(ADD_WYOMING)
    outcomes = json.loads(wyoming.stdout)
    assert len(outcomes) == 2, f"ha_add_wyoming reported {len(outcomes)} endpoints, expected 2"
    assert [o["created"] for o in outcomes] == [False, False], f"ha_add_wyoming created an entry: {outcomes}"
    assert sorted(o["entry_id"] for o in outcomes) == entries_before
    assert wyoming_entry_ids(ha) == entries_before, "wyoming config entries changed"

    wait_engines(token, ha)
    pipeline_script = run_script(CREATE_PIPELINE)
    assert pipeline_script.stdout.strip() == local_id
    assert not re.search(r"^created ", pipeline_script.stderr, re.MULTILINE), "ha_create_pipeline created a pipeline"
    listing_after = pipelines(token)
    assert sorted(p["id"] for p in listing_after["pipelines"]) == sorted(p["id"] for p in listing_before["pipelines"]), (
        "the set of pipelines changed"
    )
    assert local_pipelines(listing_after) == local_before, f"{PIPELINE_NAME!r} changed"
    assert_local_unchanged(token, ha, listing_after)
    phase("scripts", started)

    # 3. Positive run: what-time-is-it.wav through Local, stt -> tts, no tts_audio_output.
    started = time.monotonic()
    positive = pipeline_run(token, local_id, time_pcm)
    events = positive["events"]
    log(f"positive events: {[e['type'] for e in events]}")
    assert positive["result"]["success"] is True
    assert not by_type(events, "error"), f"error event(s): {by_type(events, 'error')}"
    assert one(events, "run-start")["data"]["pipeline"] == local_id

    stt_text = one(events, "stt-end")["data"]["stt_output"]["text"]
    assert "time" in stt_text,f"stt-end text {stt_text!r} does not contain 'time'"

    response = one(events, "intent-end")["data"]["intent_output"]["response"]
    log(f"positive intent-end response: {json.dumps(response)}")
    assert response["response_type"] == "action_done"
    assert "time" in response["speech_slots"]
    reply_text = response["speech"]["plain"]["speech"]
    assert re.search(r"\d", reply_text), f"reply {reply_text!r} contains no digit"

    tts_output = one(events, "tts-end")["data"]["tts_output"]
    log(f"positive tts-end tts_output: {json.dumps(tts_output)}")
    assert tts_output["url"].endswith(".mp3"), f"tts url {tts_output['url']!r} does not end .mp3"
    assert tts_output["mime_type"] == "audio/mpeg"
    assert events[-1]["type"] == "run-end"
    phase("positive run", started)

    started = time.monotonic()
    fetched = requests.get(HA_URL + tts_output["url"], timeout=RUN_TIMEOUT)
    assert fetched.status_code == 200, f"GET tts url returned {fetched.status_code}"
    mp3 = fetched.content
    log(f"tts bytes: {len(mp3)}, first 4: {mp3[:4].hex()}")
    assert len(mp3) > 1024, f"tts audio is {len(mp3)} bytes, expected > 1024"
    assert mp3[:3] == b"ID3" or (mp3[0] == 0xFF and mp3[1] & 0xE0 == 0xE0), (
        f"tts audio does not start with ID3 or an MPEG frame sync: {mp3[:4].hex()}"
    )

    decoded = subprocess.run(FFMPEG_DECODE, input=mp3, capture_output=True, check=True, timeout=DECODE_TIMEOUT)
    wav = decoded.stdout
    rate, channels, width, pcm = read_wav(wav)
    log(f"decoded wav: header {(rate, channels, width)}, {len(pcm)} PCM bytes")
    assert (rate, channels, width) == (16000, 1, 2)
    tts_text = transcribe(whisper_host, whisper_port, wav)
    assert tts_text.strip(), "Whisper returned an empty transcript for the TTS audio"
    phase("tts fetch, decode, re-transcribe", started)

    log(f"transcript fixture -> STT: {stt_text!r}")
    log(f"transcript HA reply text: {reply_text!r}")
    log(f"transcript TTS -> STT: {tts_text!r}")

    # 4a. Negative 1: WebSocket auth. The run is sent before (instead of) auth.
    started = time.monotonic()
    received = unauthenticated_run()
    log(f"negative 1 (unauthenticated run) received: {received}")
    assert received[0].get("type") == "auth_required"
    assert not any(isinstance(m, dict) and m.get("type") in ("result", "event") for m in received), (
        f"an unauthenticated socket received a result or event: {received}"
    )
    assert received[-1] == "<closed>", "the unauthenticated socket was not closed"
    assert any(isinstance(m, dict) and m.get("type") == "auth_invalid" for m in received) or received[1:] == ["<closed>"]
    phase("negative 1", started)

    # 4b. Negative 2: unknown pipeline id is an error result, not a run.
    started = time.monotonic()
    unknown = pipeline_run(token, UNKNOWN_PIPELINE, time_pcm)
    log(f"negative 2 (unknown pipeline) result: {unknown['result']}; later: {unknown['events']}")
    assert unknown["result"]["success"] is False
    assert unknown["result"]["error"]["code"] == "pipeline-not-found"
    assert unknown["events"] == [], f"a run started for an unknown pipeline: {unknown['events']}"
    phase("negative 2", started)

    # 4c. Negative 3: kitchen-light.wav names no entity; the error is spoken.
    started = time.monotonic()
    kitchen = pipeline_run(token, local_id, kitchen_pcm)
    k_events = kitchen["events"]
    log(f"negative 3 events: {[e['type'] for e in k_events]}")
    assert kitchen["result"]["success"] is True
    k_stt = one(k_events, "stt-end")["data"]["stt_output"]["text"]
    k_response = one(k_events, "intent-end")["data"]["intent_output"]["response"]
    log(f"negative 3: stt {k_stt!r}; intent-end response: {json.dumps(k_response)}")
    assert k_response["response_type"] == "error"
    assert k_response["data"]["code"] == "no_valid_targets"
    k_tts = one(k_events, "tts-end")["data"]["tts_output"]
    log(f"negative 3 tts-end tts_output: {json.dumps(k_tts)}")
    assert k_tts["url"], "kitchen-light tts-end has no url"
    assert k_events[-1]["type"] == "run-end"
    phase("negative 3", started)

    # 5. Leave the stack running with Local unchanged.
    final = pipelines(token)
    assert_local_unchanged(token, ha, final, local_id)
    assert all(state == "running" for state in compose_states(redacted_env).values())
    log(f"timings: {', '.join(f'{k}={v:.1f}s' for k, v in timings.items())}")
    log(f"gate total: {time.monotonic() - gate_started:.1f}s; stack left running, {PIPELINE_NAME} unchanged")
