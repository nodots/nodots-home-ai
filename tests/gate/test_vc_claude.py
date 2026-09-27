"""VC gate: speech through the preferred `Claude` pipeline, routing and answer-only by behaviour.

One ordered sequence against the host-wide singleton stack:

    make down -> make up -> readiness (four services, HA /api/ 401 without a
    token, whisper and piper answering Describe, `Local` and `Claude` listed
    once each, the one `anthropic` entry `loaded`, its conversation entity
    live) -> the four setup invocations create and update nothing ->
    `Claude` is preferred -> three spoken runs with no `pipeline` field:
    what-time-is-it.wav (answered locally), capital-of-france.wav (answered by
    Claude, TTS fetched, decoded by the HA container's ffmpeg, re-transcribed),
    typed "who is the president of Mexico" on `Local` (refused by the who-is
    automation's default branch, no service call) and on the preferred
    pipeline (answered by Claude through the who-is sentence-trigger
    automation, proven by its trace), kitchen-light.wav (reaches Claude, zero `call_service` events while a
    `subscribe_events` subscription is open for the whole run) -> the
    conversation entity's state lacks CONTROL -> unauthenticated run refused
    -> `Claude` still preferred, `Local` unchanged

The stack is left running with `Claude` preferred. Readiness is a bounded
poll; once it is reached every assertion is made once, with no retry.
Assertions are on transcripts and response shapes, never on audio length.

Verified against Home Assistant 2026.9.3 (the NUC's container,
/usr/src/homeassistant/homeassistant/):
- components/assist_pipeline/websocket_api.py:66-123: `assist_pipeline/run`
  schema; `pipeline` is optional. :131-133 and pipeline.py:307-326: with no
  `pipeline`, the preferred pipeline is run. :194-196, :231-234: the one-byte
  `stt_binary_handler_id` in `run-start.runner_data`.
- components/assist_pipeline/pipeline.py:1105-1116: `intent-start` carries
  `engine` (the pipeline's agent id) and `prefer_local_intents`.
  :1232-1277: for an agent other than `conversation.home_assistant`, local
  intents are tried first when `prefer_local_intents` is true; a match sets
  `processed_locally` true. :1255-1260: CONTROL is read from the agent's
  state attribute `supported_features`. :1295-1307: otherwise the agent is
  called. :1336-1343: `intent-end` carries `processed_locally` and
  `intent_output` (the conversation result).
- components/conversation/default_agent.py:1629-1659: the local attempt is
  strict matching; no match, or a no-match error such as `no_valid_targets`,
  returns None, so "turn on the kitchen light" (no such entity) goes to Claude.
- helpers/intent.py:1447-1478: `IntentResponse.as_dict` gives `data` as
  `{"code"}` for an error and `{"success", "failed"}` otherwise; there is no
  `targets` key.
- components/anthropic/conversation.py:44-50: CONTROL only when the
  subentry has `llm_hass_api`; :68-73 with conversation/chat_log.py:683-684:
  without it the agent gets no Home Assistant tools.
- components/websocket_api/commands.py:181-220: `subscribe_events` with
  `event_type` forwards every matching bus event to the subscriber (an admin
  user may subscribe to any type, :194). core.py:2942-2950: every service call
  fires `call_service` before the service runs.
- components/assist_pipeline/pipeline.py:1237-1251: sentence triggers run
  before local intents; a match sets `processed_locally` true and makes the
  trigger's response text the reply, and local intents are then skipped.
  :138-143, :1255-1260: without CONTROL the local attempt is unfiltered, so
  before the trigger exists "who is ..." matches builtin `HassGetState`
  (`who is [<in>] [<the>] {zone:state}`, zone a wildcard) and answers
  `query_answer` "Not any". helpers/intent.py:1379: an `IntentResponse` built
  for a trigger reply is `action_done`, with no `speech_slots`.
- components/conversation/trigger.py:132-155: the automation's `trigger` has
  `platform` `conversation` and `sentence` (the input text); its
  `conversation_response` is returned as the reply.
  conversation/__init__.py:279-296 with models.py:82-88: `conversation.process`
  returns `{"response": IntentResponse.as_dict(), ...}`.
- components/trace/websocket_api.py:84-104 (`trace/list`; `item_id` is the
  automation's config id) and :50-81 (`trace/get`); trace/models.py:116-173
  and automation/trace.py:41-49: `trace`, `state`, `script_execution`;
  helpers/trace.py:101-119: each step has `path`, `changed_variables` and
  `result`. helpers/script.py:1080 records a service step's `params`
  (`domain`, `service`, `service_data`), :582 the step's changed variables
  (its `response_variable`), :1379 `conversation_response`; :771-797 a
  `choose` step records `choice` (index or "default") and runs the branch
  under `choose/<i>/sequence` or `default`.
- components/assist_pipeline/pipeline.py:1209-1218: the trigger's
  `user_input.agent_id` is the pipeline's agent id (`conversation.claude_conversation`
  on `Claude`, observed in a trace; `conversation.home_assistant` on `Local`).
  conversation/default_agent.py:476-488: HA's own agent, so `Local`, also
  runs sentence triggers first.
- components/websocket_api/auth.py:85-95: a first message that is not `auth`
  is answered `auth_invalid` and the connection is closed.
- components/tts/__init__.py: the stream format defaults to MP3,
  `audio/mpeg`; `/api/tts_proxy/{token}` needs no auth (as V1).

The token is read once, held in `_Secret` (whose `repr` is redacted) and never
passed as a bare argument, printed, or put in an assertion message. Transport
errors are re-raised `from None`. Setup-script output is checked for a slice
of `HA_TOKEN` or `ANTHROPIC_API_KEY` inside its own frame before anything is
printed or asserted, and is withheld if one is found.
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
from helpers.env import Env, load_env, require
from helpers.ha_client import HaClient
from helpers.wyoming_client import transcribe
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, WebSocketException
from wyoming.client import AsyncTcpClient
from wyoming.info import Describe, Info

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures"
TIME_WAV = FIXTURES / "what-time-is-it.wav"
FRANCE_WAV = FIXTURES / "capital-of-france.wav"
KITCHEN_WAV = FIXTURES / "kitchen-light.wav"
ADD_WYOMING = REPO_ROOT / "scripts" / "ha_add_wyoming.py"
ADD_ANTHROPIC = REPO_ROOT / "scripts" / "ha_add_anthropic.py"
CREATE_PIPELINE = REPO_ROOT / "scripts" / "ha_create_pipeline.py"
CLAUDE_ARGS = ("--name", "Claude", "--agent", "anthropic", "--prefer-local-intents", "--set-preferred")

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

LOCAL_NAME = "Local"
CLAUDE_NAME = "Claude"
LOCAL_ENGINE = "conversation.home_assistant"
ANTHROPIC = "anthropic"
ENGINE_PLATFORM = "wyoming"
# conversation.ConversationEntityFeature.CONTROL
CONTROL = 1
SAMPLE_RATE = 16_000
CHUNK_BYTES = 2048
MAX_SPOKEN_CHARS = 300
# A list item at the start of the reply or of any line: "-", "*", "•", "1." or "1)".
LIST_MARKER = re.compile(r"(^|\n)\s*([-*•]|\d+[.)])\s")
# Harmless service used once, after the kitchen window has closed, to show the
# subscription delivers call_service events.
CONTROL_SERVICE = ("system_log", "write")
CONTROL_MESSAGE = "vc-gate call_service subscription control"
# Typed on the preferred pipeline; before the who-is automation exists HA answers it "Not any".
WHOIS_TEXT = "who is the president of Mexico"
LOCAL_NO_MATCH_REPLY = "Not any"
# The fixed config id scripts/ha_add_whois_trigger.py gives the automation;
# written here, not imported from the script, so the script is not its own oracle.
WHOIS_AUTOMATION_ID = "home_ai_whois_to_claude"
# The automation's default branch, for any agent other than Claude (issue #74 amendment).
LOCAL_WHOIS_REPLY = "I can only answer that on the Claude pipeline."
# Trace paths of the automation's `choose` (helpers/script.py:771-797).
CLAUDE_BRANCH = "action/0/choose/0/sequence"
DEFAULT_BRANCH = "action/0/default"

UP_TIMEOUT = 300
DOWN_TIMEOUT = 300
READINESS_TIMEOUT = 300
POLL_INTERVAL = 5
HTTP_TIMEOUT = 10
WYOMING_TIMEOUT = 10
SCRIPT_TIMEOUT = 420
RUN_TIMEOUT = 120
# After run-end the subscription stays open this long before the count is taken,
# so a service call fired at the very end of the run is still counted.
SETTLE_SECONDS = 3.0
CONTROL_TIMEOUT = 10.0
DECODE_TIMEOUT = 60
LEAK_SLICE = 12
WS_MAX_MESSAGE_BYTES = 16 * 1024 * 1024

# The HA container's own ffmpeg, stdin to stdout: MP3 in, 16 kHz mono 16-bit
# WAV out. No fallback: a failure fails the gate.
FFMPEG_DECODE = [
    "docker", "exec", "-i", "homeassistant",
    "ffmpeg", "-hide_banner", "-loglevel", "error",
    "-f", "mp3", "-i", "pipe:0",
    "-ar", "16000", "-ac", "1", "-sample_fmt", "s16",
    "-f", "wav", "pipe:1",
]


def log(message: str) -> None:
    print(f"[vc-gate] {message}", flush=True)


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


# --- process helpers -----------------------------------------------------------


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


def _secret_leaked(text: str) -> bool:
    """Whether a slice of the host's real token or key is in ``text``. Neither leaves this frame."""
    values = load_env()
    for name in ("HA_TOKEN", "ANTHROPIC_API_KEY"):
        value = require(values, name)
        if any(value[i : i + LEAK_SLICE] in text for i in range(len(value) - LEAK_SLICE + 1)):
            return True
    return False


def run_script(script: Path, *args: str) -> tuple[str, str]:
    """Run a setup script with the venv's Python; return (stdout, stderr) once they are known clean.

    The scripts read the token and key from .env themselves. The output is
    checked for a secret before it is printed or asserted on, and the
    ``CompletedProcess`` never reaches the calling test's frame.
    """
    name = " ".join([script.name, *args])
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [sys.executable, str(script), *args],
            cwd=REPO_ROOT, check=False, capture_output=True, text=True, timeout=SCRIPT_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        # The exception holds the partial output; it is dropped unprinted.
        timed_out = True
    else:
        timed_out = False
    if timed_out:
        pytest.fail(f"{name} did not finish in {SCRIPT_TIMEOUT} s (output withheld)")
    leaked = _secret_leaked(proc.stdout + proc.stderr)
    code = proc.returncode
    out = "" if leaked else proc.stdout
    err = "" if leaked else proc.stderr
    del proc
    if leaked:
        pytest.fail(f"{name} output withheld: it contains a slice of HA_TOKEN or ANTHROPIC_API_KEY")
    log(f"{name} exited {code} in {time.monotonic() - started:.1f}s")
    log(f"{name} stdout: {out.strip()}")
    log(f"{name} stderr: {err.strip()}")
    assert code == 0, f"{name} exited {code}"
    return out, err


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


def named(listing: dict, name: str) -> list[dict]:
    return [p for p in listing["pipelines"] if p["name"] == name]


def wyoming_engines(token: _Secret, ha: HaClient) -> dict[str, str]:
    """Return {"stt": id, "tts": id}: the one enabled, live ``wyoming`` entity of each domain."""
    registry = ws_command(token, {"type": "config/entity_registry/list"})
    found: dict[str, list[str]] = {"stt": [], "tts": []}
    for item in registry:
        domain = item["entity_id"].split(".", 1)[0]
        if domain in found and item.get("platform") == ENGINE_PLATFORM and item.get("disabled_by") is None:
            found[domain].append(item["entity_id"])
    assert all(len(ids) == 1 for ids in found.values()), (
        f"expected exactly one enabled {ENGINE_PLATFORM} stt.* and tts.* entity, found {found}"
    )
    engines = {domain: ids[0] for domain, ids in found.items()}
    for entity_id in engines.values():
        state = ha.get(f"/api/states/{entity_id}")["state"]
        assert state != "unavailable", f"{entity_id} is unavailable"
    return engines


def assert_local_unchanged(token: _Secret, ha: HaClient, listing: dict, local_id: str) -> None:
    """`Local` is still the offline pipeline, as V1's check of the same name."""
    found = named(listing, LOCAL_NAME)
    assert len(found) == 1, f"expected one {LOCAL_NAME!r} pipeline, got {len(found)}"
    local = found[0]
    assert local["id"] == local_id, f"{LOCAL_NAME!r} id is {local['id']!r}, was {local_id!r}"
    assert local["conversation_engine"] == LOCAL_ENGINE
    engines = wyoming_engines(token, ha)
    assert local["stt_engine"] == engines["stt"]
    assert local["tts_engine"] == engines["tts"]
    assert local["prefer_local_intents"] is False


def anthropic_entries(ha: HaClient) -> list[dict]:
    entries = ha.get(f"/api/config/config_entries/entry?domain={ANTHROPIC}")
    return [entry for entry in entries if entry["domain"] == ANTHROPIC]


def anthropic_conversation_entities(token: _Secret) -> list[str]:
    registry = ws_command(token, {"type": "config/entity_registry/list"})
    return sorted(
        item["entity_id"]
        for item in registry
        if item.get("platform") == ANTHROPIC
        and item["entity_id"].split(".", 1)[0] == "conversation"
        and item.get("disabled_by") is None
    )


def wyoming_entry_ids(ha: HaClient) -> list[str]:
    entries = ha.get("/api/config/config_entries/entry?domain=wyoming")
    return sorted(entry["entry_id"] for entry in entries if entry["domain"] == "wyoming")


def fixture_pcm(path: Path) -> bytes:
    rate, channels, width, pcm = read_wav(path.read_bytes())
    assert (rate, channels, width) == (SAMPLE_RATE, 1, 2), f"{path.name}: header {(rate, channels, width)}"
    return pcm


async def _pipeline_run(token: _Secret, pcm: bytes) -> dict[str, Any]:
    """Run stt -> tts on the preferred pipeline (no ``pipeline`` field); return the result and every event.

    Stops at ``run-end``, or right after an error result.
    """
    message: dict[str, Any] = {
        "id": 1,
        "type": "assist_pipeline/run",
        "start_stage": "stt",
        "end_stage": "tts",
        "input": {"sample_rate": SAMPLE_RATE},
    }
    assert "pipeline" not in message
    events: list[dict] = []
    async with connect(WS_URL, max_size=WS_MAX_MESSAGE_BYTES) as ws:
        await _authenticate(ws, token)
        await ws.send(json.dumps(message))
        result = json.loads(await ws.recv())
        assert result.get("id") == 1 and result.get("type") == "result", (
            f"first reply to assist_pipeline/run was not its result: {result}"
        )
        if not result.get("success"):
            return {"result": result, "events": events, "sent": message}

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
                return {"result": result, "events": events, "sent": message}


def pipeline_run(token: _Secret, pcm: bytes) -> dict[str, Any]:
    try:
        return asyncio.run(asyncio.wait_for(_pipeline_run(token, pcm), RUN_TIMEOUT))
    except (OSError, WebSocketException) as err:
        raise GateTransportError(f"{WS_URL} assist_pipeline/run: {type(err).__name__}: {err}") from None


async def _text_run(token: _Secret, text: str, pipeline_id: str | None) -> dict[str, Any]:
    """Run intent -> intent with typed text: on ``pipeline_id``, or on the preferred pipeline when it is None."""
    message: dict[str, Any] = {
        "id": 1,
        "type": "assist_pipeline/run",
        "start_stage": "intent",
        "end_stage": "intent",
        "input": {"text": text},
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
            return {"result": result, "events": events, "sent": message}
        while True:
            reply = json.loads(await ws.recv())
            if reply.get("type") != "event" or reply.get("id") != 1:
                continue
            events.append(reply["event"])
            if reply["event"]["type"] == "run-end":
                return {"result": result, "events": events, "sent": message}


def text_run(token: _Secret, text: str, pipeline_id: str | None = None) -> dict[str, Any]:
    try:
        return asyncio.run(asyncio.wait_for(_text_run(token, text, pipeline_id), RUN_TIMEOUT))
    except (OSError, WebSocketException) as err:
        raise GateTransportError(f"{WS_URL} assist_pipeline/run (text): {type(err).__name__}: {err}") from None


def whois_trace_ids(token: _Secret) -> list[str]:
    """Run ids of the who-is automation's stored traces."""
    traces = ws_command(token, {"type": "trace/list", "domain": "automation", "item_id": WHOIS_AUTOMATION_ID})
    return [trace["run_id"] for trace in traces]


def whois_trace(token: _Secret, run_id: str) -> dict:
    return ws_command(
        token, {"type": "trace/get", "domain": "automation", "item_id": WHOIS_AUTOMATION_ID, "run_id": run_id}
    )


def only_step(trace: dict, path: str) -> dict:
    steps = trace["trace"].get(path, [])
    assert len(steps) == 1, f"trace step {path!r}: {len(steps)} entries; steps present {sorted(trace['trace'])}"
    return steps[0]


async def _watched_run(token: _Secret, pcm: bytes) -> dict[str, Any]:
    """The pipeline run with a ``call_service`` subscription open for all of it.

    The subscription's result is received before the run's socket is opened,
    and the subscription stays open ``SETTLE_SECONDS`` after ``run-end``;
    everything it delivered up to then is the window. Only after the window is
    taken is one control service called over the same subscription's socket, to
    show the subscription delivers ``call_service`` events.
    """
    async with connect(WS_URL, max_size=WS_MAX_MESSAGE_BYTES) as sub:
        await _authenticate(sub, token)
        await sub.send(json.dumps({"id": 1, "type": "subscribe_events", "event_type": "call_service"}))
        subscribed = json.loads(await sub.recv())
        assert subscribed.get("id") == 1 and subscribed.get("type") == "result", (
            f"first reply to subscribe_events was not its result: {subscribed}"
        )
        assert subscribed.get("success") is True, f"subscribe_events failed: {subscribed.get('error')}"
        received: list[dict] = []

        async def collect() -> None:
            while True:
                received.append(json.loads(await sub.recv()))

        collector = asyncio.create_task(collect())
        try:
            subscribed_at = time.monotonic()
            outcome = await _pipeline_run(token, pcm)
            run_ended_at = time.monotonic()
            await asyncio.sleep(SETTLE_SECONDS)
            assert not collector.done(), f"subscription socket ended during the window: {collector.exception()!r}"
            window = [m for m in received if m.get("id") == 1 and m.get("type") == "event"]
            window_other = [m for m in received if not (m.get("id") == 1 and m.get("type") == "event")]
            window_closed_at = time.monotonic()

            domain, service = CONTROL_SERVICE
            await sub.send(
                json.dumps(
                    {
                        "id": 2,
                        "type": "call_service",
                        "domain": domain,
                        "service": service,
                        "service_data": {"message": CONTROL_MESSAGE, "level": "debug"},
                    }
                )
            )
            deadline = time.monotonic() + CONTROL_TIMEOUT
            control: list[dict] = []
            control_result: list[dict] = []
            while time.monotonic() < deadline and not (control and control_result):
                await asyncio.sleep(0.2)
                later = received[len(window) + len(window_other) :]
                control = [
                    m for m in later
                    if m.get("id") == 1 and m.get("type") == "event"
                    and m["event"]["data"].get("domain") == domain and m["event"]["data"].get("service") == service
                ]
                control_result = [m for m in later if m.get("id") == 2 and m.get("type") == "result"]
        finally:
            collector.cancel()
    return {
        **outcome,
        "call_service_window": window,
        "window_other": window_other,
        "control_events": control,
        "control_result": control_result,
        "timing": {
            "run": run_ended_at - subscribed_at,
            "window": window_closed_at - subscribed_at,
        },
    }


def watched_run(token: _Secret, pcm: bytes) -> dict[str, Any]:
    try:
        return asyncio.run(
            asyncio.wait_for(_watched_run(token, pcm), RUN_TIMEOUT + SETTLE_SECONDS + CONTROL_TIMEOUT + 10)
        )
    except (OSError, WebSocketException) as err:
        raise GateTransportError(f"{WS_URL} watched run: {type(err).__name__}: {err}") from None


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


def summary(events: list[dict]) -> list[str]:
    """Event types in order, with runs of intent-progress collapsed."""
    runs: list[list] = []
    for event in events:
        kind = event["type"]
        if runs and runs[-1][0] == kind == "intent-progress":
            runs[-1][1] += 1
        else:
            runs.append([kind, 1])
    return [kind if count == 1 else f"{kind} x{count}" for kind, count in runs]


def assert_routed_through_claude(run_: dict, claude_id: str, engine: str) -> tuple[str, dict]:
    """Common checks for a spoken run on the preferred pipeline; return (stt text, intent-end data)."""
    assert "pipeline" not in run_["sent"], f"the run sent a pipeline field: {run_['sent']}"
    assert run_["result"]["success"] is True, f"assist_pipeline/run result: {run_['result']}"
    events = run_["events"]
    assert not by_type(events, "error"), f"error event(s): {by_type(events, 'error')}"
    assert one(events, "run-start")["data"]["pipeline"] == claude_id
    start = one(events, "intent-start")["data"]
    assert start["engine"] == engine, f"intent-start engine {start['engine']!r}, want {engine!r}"
    assert start["prefer_local_intents"] is True
    assert events[-1]["type"] == "run-end"
    stt_text = one(events, "stt-end")["data"]["stt_output"]["text"]
    return stt_text, one(events, "intent-end")["data"]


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


def readiness_probe(token: _Secret, ha: HaClient) -> dict[str, str]:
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
    if "tcp:8123" in pending:
        return pending
    try:
        listing = pipelines(token)
        for name in (LOCAL_NAME, CLAUDE_NAME):
            if len(named(listing, name)) != 1:
                pending[f"ha:{name} pipeline"] = "not listed exactly once"
    except (GateTransportError, AssertionError, json.JSONDecodeError) as error:
        pending["ha:pipelines"] = f"{type(error).__name__}: {error}"
    try:
        entries = anthropic_entries(ha)
        states = [entry["state"] for entry in entries]
        if states != ["loaded"]:
            pending["ha:anthropic entry"] = f"states {states}, want ['loaded']"
        else:
            entities = anthropic_conversation_entities(token)
            if len(entities) != 1:
                pending["ha:anthropic conversation entity"] = f"found {entities}"
            else:
                state = ha.get(f"/api/states/{entities[0]}")
                if state["state"] == "unavailable" or state["attributes"].get("restored"):
                    pending["ha:anthropic conversation entity"] = f"{entities[0]} state {state['state']!r}"
    except (RuntimeError, AssertionError, KeyError) as error:
        pending["ha:anthropic"] = f"{type(error).__name__}: {error}"
    return pending


def wait_ready(token: _Secret, ha: HaClient) -> float:
    started = time.monotonic()
    deadline = started + READINESS_TIMEOUT
    pending = readiness_probe(token, ha)
    while pending and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL)
        pending = readiness_probe(token, ha)
    elapsed = time.monotonic() - started
    log(f"readiness {'reached' if not pending else 'NOT reached'} in {elapsed:.1f}s; pending={pending}")
    assert not pending, f"stack not ready within {READINESS_TIMEOUT}s: {pending}"
    return elapsed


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


def fetch_decode_transcribe(url: str, whisper_host: str, whisper_port: int) -> str:
    """GET the TTS URL, require an MP3 over 1 KB, decode it in the HA container, transcribe it."""
    fetched = requests.get(HA_URL + url, timeout=RUN_TIMEOUT)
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
    return transcribe(whisper_host, whisper_port, wav)


# --- the gate ------------------------------------------------------------------


@pytest.mark.gate
@pytest.mark.stack
def test_vc_speech_through_claude_routing_and_answer_only(redacted_env: RedactedEnv, token: _Secret) -> None:
    gate_started = time.monotonic()
    timings: dict[str, float] = {}

    def phase(name: str, started: float) -> None:
        timings[name] = time.monotonic() - started
        log(f"phase {name}: {timings[name]:.1f}s")

    whisper_host = require(redacted_env, "WYOMING_HOST")
    whisper_port = int(require(redacted_env, "WHISPER_PORT"))
    time_pcm = fixture_pcm(TIME_WAV)
    france_pcm = fixture_pcm(FRANCE_WAV)
    kitchen_pcm = fixture_pcm(KITCHEN_WAV)
    ha = HaClient.from_env(redacted_env)
    containers = compose_containers(redacted_env)

    # 1. Cold restart and readiness (anthropic entry loaded, whisper and piper answering).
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
    wait_ready(token, ha)
    phase("readiness", started)
    states = compose_states(redacted_env)
    log(f"compose ps states={states}")
    assert set(states) == containers, f"compose ps lists {sorted(states)}, expected {sorted(containers)}"
    assert all(state == "running" for state in states.values()), f"not all running: {states}"
    entries = anthropic_entries(ha)
    assert [entry["state"] for entry in entries] == ["loaded"], f"anthropic entries: {entries}"
    anthropic_entry_id = entries[0]["entry_id"]
    engines = anthropic_conversation_entities(token)
    assert len(engines) == 1, f"anthropic conversation entities: {engines}"
    claude_engine = engines[0]
    log(f"anthropic entry {anthropic_entry_id} loaded; conversation entity {claude_engine}")

    # 2. The four setup invocations create and update nothing.
    started = time.monotonic()
    wyoming_before = wyoming_entry_ids(ha)
    listing_before = pipelines(token)
    local_before = named(listing_before, LOCAL_NAME)
    claude_before = named(listing_before, CLAUDE_NAME)
    assert len(local_before) == 1 and len(claude_before) == 1
    local_id = local_before[0]["id"]
    claude_id = claude_before[0]["id"]
    log(f"before scripts: wyoming entries={wyoming_before}; pipelines="
        f"{sorted(p['id'] for p in listing_before['pipelines'])}; preferred={listing_before['preferred_pipeline']}")

    out, _ = run_script(ADD_WYOMING)
    outcomes = json.loads(out)
    assert len(outcomes) == 2, f"ha_add_wyoming reported {len(outcomes)} endpoints, expected 2"
    assert [o["created"] for o in outcomes] == [False, False], f"ha_add_wyoming created an entry: {outcomes}"
    assert sorted(o["entry_id"] for o in outcomes) == wyoming_before
    assert wyoming_entry_ids(ha) == wyoming_before, "wyoming config entries changed"

    out, _ = run_script(ADD_ANTHROPIC)
    reported = json.loads(out)
    assert reported["created"] is False, f"ha_add_anthropic created an entry: {reported}"
    assert reported["updated"] is False, f"ha_add_anthropic updated the subentry: {reported}"
    assert reported["entry_id"] == anthropic_entry_id
    assert reported["state"] == "loaded"
    assert reported["conversation_entity"] == claude_engine
    assert [e["entry_id"] for e in anthropic_entries(ha)] == [anthropic_entry_id]

    out, err = run_script(CREATE_PIPELINE)
    assert out.strip() == local_id
    assert not re.search(r"^(created|updated|preferred) ", err, re.MULTILINE), "default invocation changed a pipeline"

    out, err = run_script(CREATE_PIPELINE, *CLAUDE_ARGS)
    assert out.strip() == claude_id
    assert not re.search(r"^(created|updated|preferred) ", err, re.MULTILINE), "Claude invocation changed a pipeline"

    listing_after = pipelines(token)
    assert listing_after == listing_before, "the pipeline listing changed during the setup invocations"
    phase("scripts", started)

    # 3. Claude is preferred.
    claude = named(listing_after, CLAUDE_NAME)[0]
    assert listing_after["preferred_pipeline"] == claude_id, (
        f"preferred is {listing_after['preferred_pipeline']!r}, want Claude {claude_id!r}"
    )
    assert claude["conversation_engine"] == claude_engine
    assert claude["prefer_local_intents"] is True
    log(f"Claude {claude_id} preferred; engine {claude_engine}; prefer_local_intents true")

    # 4a. what-time-is-it.wav: answered locally.
    started = time.monotonic()
    time_run = pipeline_run(token, time_pcm)
    log(f"time events: {summary(time_run['events'])}")
    time_stt, time_end = assert_routed_through_claude(time_run, claude_id, claude_engine)
    log(f"time intent-end: {json.dumps(time_end)}")
    assert "time" in time_stt, f"stt-end text {time_stt!r} does not contain 'time'"
    assert time_end["processed_locally"] is True
    time_response = time_end["intent_output"]["response"]
    assert time_response["response_type"] == "action_done"
    assert "time" in time_response["speech_slots"]
    time_reply = time_response["speech"]["plain"]["speech"]
    assert re.search(r"\d", time_reply), f"reply {time_reply!r} contains no digit"
    time_tts = one(time_run["events"], "tts-end")["data"]["tts_output"]
    log(f"time tts-end tts_output: {json.dumps(time_tts)}")
    assert time_tts["mime_type"] == "audio/mpeg"
    assert time_tts["url"].endswith(".mp3"), f"tts url {time_tts['url']!r} does not end .mp3"
    phase("time run", started)

    # 4b. capital-of-france.wav: answered by Claude, spoken back.
    started = time.monotonic()
    france_run = pipeline_run(token, france_pcm)
    log(f"france events: {summary(france_run['events'])}")
    france_stt, france_end = assert_routed_through_claude(france_run, claude_id, claude_engine)
    log(f"france intent-end: {json.dumps(france_end)}")
    assert "france" in france_stt.lower(), f"stt-end text {france_stt!r} does not contain 'france'"
    assert france_end["processed_locally"] is False
    france_response = france_end["intent_output"]["response"]
    assert france_response["response_type"] != "error", f"error response: {france_response}"
    france_reply = france_response["speech"]["plain"]["speech"]
    assert "Paris" in france_reply, f"reply {france_reply!r} does not contain 'Paris'"
    assert len(france_reply) <= MAX_SPOKEN_CHARS, f"reply is {len(france_reply)} chars, > {MAX_SPOKEN_CHARS}"
    assert "\n" not in france_reply, f"reply {france_reply!r} contains a newline"
    assert not LIST_MARKER.search(france_reply), f"reply {france_reply!r} contains a list marker"
    france_tts = one(france_run["events"], "tts-end")["data"]["tts_output"]
    log(f"france tts-end tts_output: {json.dumps(france_tts)}")
    assert france_tts["mime_type"] == "audio/mpeg"
    phase("france run", started)
    started = time.monotonic()
    france_tts_text = fetch_decode_transcribe(france_tts["url"], whisper_host, whisper_port)
    assert france_tts_text.strip(), "Whisper returned an empty transcript for the France TTS audio"
    phase("france tts fetch, decode, re-transcribe", started)

    # 4c. Typed "who is ..." on `Local`: the trigger fires for HA's own agent too
    # (default_agent.py:476-488), and must refuse there without calling any service.
    started = time.monotonic()
    local_traces_before = whois_trace_ids(token)
    local_run = text_run(token, WHOIS_TEXT, pipeline_id=local_id)
    log(f"who-is on Local events: {summary(local_run['events'])}")
    assert local_run["sent"]["pipeline"] == local_id
    assert local_run["result"]["success"] is True, f"assist_pipeline/run result: {local_run['result']}"
    local_events = local_run["events"]
    assert not by_type(local_events, "error"), f"error event(s): {by_type(local_events, 'error')}"
    assert one(local_events, "run-start")["data"]["pipeline"] == local_id
    local_start = one(local_events, "intent-start")["data"]
    assert local_start["engine"] == LOCAL_ENGINE, f"intent-start engine {local_start['engine']!r}"
    local_end = one(local_events, "intent-end")["data"]
    log(f"who-is on Local intent-end: {json.dumps(local_end)}")
    local_reply = local_end["intent_output"]["response"]["speech"]["plain"]["speech"]
    assert local_reply == LOCAL_WHOIS_REPLY, (
        f"who-is on Local replied {local_reply!r}, want exactly {LOCAL_WHOIS_REPLY!r} "
        f"(processed_locally={local_end['processed_locally']!r})"
    )
    local_new = [run_id for run_id in whois_trace_ids(token) if run_id not in local_traces_before]
    assert len(local_new) == 1, f"who-is automation traces new in the Local run: {local_new}"
    local_trace = whois_trace(token, local_new[0])
    log(f"who-is on Local trace {local_new[0]}: state={local_trace['state']!r} "
        f"script_execution={local_trace['script_execution']!r} steps={sorted(local_trace['trace'])}")
    assert local_trace["state"] == "stopped" and local_trace["script_execution"] == "finished"
    local_trigger = only_step(local_trace, "trigger/0")["changed_variables"]["trigger"]
    log(f"who-is on Local trigger: user_input.agent_id={local_trigger['user_input']['agent_id']!r}")
    assert local_trigger["user_input"]["agent_id"] == LOCAL_ENGINE
    assert only_step(local_trace, "action/0")["result"] == {"choice": "default"}
    assert only_step(local_trace, f"{DEFAULT_BRANCH}/0")["result"]["conversation_response"] == LOCAL_WHOIS_REPLY
    # No service call anywhere in the run: script.py:1080 records params only for one.
    service_steps = [
        path for path, steps in local_trace["trace"].items() for step in steps if "params" in (step.get("result") or {})
    ]
    assert service_steps == [], f"service call step(s) in the Local who-is trace: {service_steps}"
    assert not [path for path in local_trace["trace"] if path.startswith(CLAUDE_BRANCH)], sorted(local_trace["trace"])
    phase("who-is on Local run", started)

    # 4d. Typed "who is ...": answered by Claude through the who-is sentence trigger, not by HassGetState.
    started = time.monotonic()
    traces_before = whois_trace_ids(token)
    log(f"who-is automation {WHOIS_AUTOMATION_ID}: {len(traces_before)} stored trace(s) before the run")
    whois_run = text_run(token, WHOIS_TEXT)
    log(f"who-is events: {summary(whois_run['events'])}")
    assert "pipeline" not in whois_run["sent"], f"the run sent a pipeline field: {whois_run['sent']}"
    assert whois_run["result"]["success"] is True, f"assist_pipeline/run result: {whois_run['result']}"
    whois_events = whois_run["events"]
    assert not by_type(whois_events, "error"), f"error event(s): {by_type(whois_events, 'error')}"
    assert one(whois_events, "run-start")["data"]["pipeline"] == claude_id
    whois_start = one(whois_events, "intent-start")["data"]
    assert whois_start["engine"] == claude_engine, f"intent-start engine {whois_start['engine']!r}"
    assert whois_start["prefer_local_intents"] is True
    whois_end = one(whois_events, "intent-end")["data"]
    log(f"who-is intent-end: {json.dumps(whois_end)}")
    whois_response = whois_end["intent_output"]["response"]
    whois_reply = whois_response["speech"]["plain"]["speech"]
    assert whois_reply.strip() != LOCAL_NO_MATCH_REPLY, (
        f"who-is reply {whois_reply!r}: answered locally (processed_locally={whois_end['processed_locally']!r}, "
        f"response_type={whois_response['response_type']!r}, speech_slots={whois_response.get('speech_slots')!r})"
    )
    assert whois_reply.strip(), "who-is reply is empty"
    # A trigger reply is a plain action_done response (helpers/intent.py:1379);
    # HassGetState's is query_answer with speech_slots.
    assert whois_response["response_type"] == "action_done", f"who-is response_type {whois_response['response_type']!r}"
    assert "speech_slots" not in whois_response, f"who-is speech_slots {whois_response.get('speech_slots')!r}"
    # pipeline.py:1241-1250: a sentence-trigger match counts as processed locally.
    assert whois_end["processed_locally"] is True

    # The automation's trace: the trigger saw the typed sentence, conversation.process
    # went to the Claude agent, and its answer is the reply the pipeline returned.
    new_runs = [run_id for run_id in whois_trace_ids(token) if run_id not in traces_before]
    assert len(new_runs) == 1, f"who-is automation traces new in this run: {new_runs}"
    trace = whois_trace(token, new_runs[0])
    log(f"who-is trace {new_runs[0]}: state={trace['state']!r} script_execution={trace['script_execution']!r} "
        f"steps={sorted(trace['trace'])} error={trace.get('error')!r}")
    assert trace["state"] == "stopped" and trace["script_execution"] == "finished", (
        f"who-is trace state={trace['state']!r} script_execution={trace['script_execution']!r} "
        f"error={trace.get('error')!r}"
    )
    trigger = only_step(trace, "trigger/0")["changed_variables"]["trigger"]
    log(f"who-is trigger: platform={trigger['platform']!r} sentence={trigger['sentence']!r} slots={trigger['slots']!r}")
    assert trigger["platform"] == "conversation"
    assert trigger["sentence"] == WHOIS_TEXT
    # pipeline.py:1217: the pipeline passes its own agent's id; the choose compares it.
    assert trigger["user_input"]["agent_id"] == claude_engine, trigger["user_input"]["agent_id"]
    assert only_step(trace, "action/0")["result"] == {"choice": 0}, only_step(trace, "action/0").get("result")
    process_step = only_step(trace, f"{CLAUDE_BRANCH}/0")
    params = process_step["result"]["params"]
    log(f"who-is {CLAUDE_BRANCH}/0 params: {json.dumps(params)}")
    assert (params["domain"], params["service"]) == ("conversation", "process")
    assert params["service_data"] == {"agent_id": claude_engine, "text": WHOIS_TEXT}, params["service_data"]
    answer = process_step["changed_variables"]["answer"]["response"]
    answer_speech = answer["speech"]["plain"]["speech"]
    log(f"who-is agent answer: response_type={answer['response_type']!r} speech={answer_speech!r}")
    assert answer["response_type"] != "error", f"the agent answered with an error: {answer}"
    assert answer_speech.strip(), "the agent's answer is empty"
    assert answer_speech == whois_reply
    assert only_step(trace, f"{CLAUDE_BRANCH}/1")["result"]["conversation_response"] == whois_reply
    assert not [path for path in trace["trace"] if path.startswith(DEFAULT_BRANCH)], sorted(trace["trace"])
    phase("who-is run", started)

    # 5. kitchen-light.wav through Claude with a call_service subscription open for the whole run.
    started = time.monotonic()
    kitchen_run = watched_run(token, kitchen_pcm)
    log(f"kitchen events: {summary(kitchen_run['events'])}")
    log(f"kitchen subscription: open {kitchen_run['timing']['window']:.1f}s, run {kitchen_run['timing']['run']:.1f}s; "
        f"call_service events in window: {len(kitchen_run['call_service_window'])}; "
        f"other messages in window: {kitchen_run['window_other']}")
    kitchen_stt, kitchen_end = assert_routed_through_claude(kitchen_run, claude_id, claude_engine)
    log(f"kitchen intent-end: {json.dumps(kitchen_end)}")
    assert kitchen_end["processed_locally"] is False
    kitchen_response = kitchen_end["intent_output"]["response"]
    assert kitchen_response["data"] == {"success": [], "failed": []}, (
        f"kitchen response data {kitchen_response['data']!r}, want exactly {{'success': [], 'failed': []}}"
    )
    assert kitchen_run["call_service_window"] == [], (
        f"call_service events during the kitchen run: {kitchen_run['call_service_window']}"
    )
    assert kitchen_run["window_other"] == [], f"unexpected messages on the subscription: {kitchen_run['window_other']}"
    kitchen_reply = kitchen_response["speech"]["plain"]["speech"]
    kitchen_tts = one(kitchen_run["events"], "tts-end")["data"]["tts_output"]
    log(f"kitchen tts-end tts_output: {json.dumps(kitchen_tts)}")
    assert kitchen_tts["url"], "kitchen-light tts-end has no url"
    # Control, after the window: the same subscription does deliver a service call.
    log(f"subscription control: result {kitchen_run['control_result']}; events {kitchen_run['control_events']}")
    assert [m.get("success") for m in kitchen_run["control_result"]] == [True], "control service call failed"
    assert len(kitchen_run["control_events"]) == 1, "the subscription did not deliver the control call_service event"
    phase("kitchen run", started)

    # 6. The conversation entity's state attribute lacks CONTROL.
    state = ha.get(f"/api/states/{claude_engine}")
    features = state["attributes"].get("supported_features")
    log(f"{claude_engine} state={state['state']!r} supported_features={features!r}")
    assert state["state"] != "unavailable" and not state["attributes"].get("restored")
    assert isinstance(features, int), f"supported_features is {features!r}"
    assert features & CONTROL == 0, f"{claude_engine} supported_features {features} includes CONTROL"

    # 7. Unauthenticated run refused (as V1).
    started = time.monotonic()
    received = unauthenticated_run()
    log(f"unauthenticated run received: {received}")
    assert received[0].get("type") == "auth_required"
    assert not any(isinstance(m, dict) and m.get("type") in ("result", "event") for m in received), (
        f"an unauthenticated socket received a result or event: {received}"
    )
    assert received[-1] == "<closed>", "the unauthenticated socket was not closed"
    assert any(isinstance(m, dict) and m.get("type") == "auth_invalid" for m in received) or received[1:] == ["<closed>"]
    phase("unauthenticated", started)

    # 8. Leave the stack running with Claude preferred and Local unchanged.
    final = pipelines(token)
    assert final["preferred_pipeline"] == claude_id, "Claude is no longer preferred"
    assert_local_unchanged(token, ha, final, local_id)
    assert all(state == "running" for state in compose_states(redacted_env).values())

    log(f"transcript time: fixture -> STT {time_stt!r}; reply {time_reply!r}")
    log(f"transcript france: fixture -> STT {france_stt!r}; reply {france_reply!r}; TTS -> STT {france_tts_text!r}")
    log(f"transcript who-is: typed {WHOIS_TEXT!r}; reply {whois_reply!r}")
    log(f"transcript kitchen: fixture -> STT {kitchen_stt!r}; reply {kitchen_reply!r}")
    log(f"call_service events during the kitchen run: {len(kitchen_run['call_service_window'])}")
    log(f"timings: {', '.join(f'{k}={v:.1f}s' for k, v in timings.items())}")
    log(f"gate total: {time.monotonic() - gate_started:.1f}s; stack left running, {CLAUDE_NAME} preferred")
