"""The ``anthropic`` config entry, created by ``scripts/ha_add_anthropic.py``.

The stub tests need no stack. They point ``--url`` at an in-process stub that
serves the config-entry REST endpoints and a minimal WebSocket
``config/entity_registry/list`` on one port, and records every request. Their
keys are fakes; each asserts that no 8-character slice of the key reaches the
script's stdout or stderr.

The stub also serves the conversation subentry's reconfigure flow
(``/api/config/config_entries/subentries/flow``), WebSocket
``config_entries/subentries/list`` and the conversation entity's state. Its
``supported_features`` keeps its old value for a few reads after a write, as
the real attribute does until HA has reloaded the entry.

The ``stack`` tests run against the singleton HA on the execution host, whose
``.env`` holds the real ``ANTHROPIC_API_KEY``. They run in file order: the first
runs the script (creating the entry the first time it ever runs on a host, and
reporting it thereafter; the run that first finds device control on turns it
off); the next two read the result back from HA's state attribute, the
reconfigure form and the device registry; then the script runs again and must
change nothing; one test starts its own flow with a known-bad key and deletes
that flow; the last asks the agent one question (one Haiku call). None of them
deletes the ``anthropic`` entry or its subentries; only the script edits the
conversation subentry.

No test here holds the real key in a local variable or takes the ``env``
fixture directly: pytest prints a failing frame's arguments and, with
``--showlocals``, its locals. ``_real_key_leaked`` loads the key inside its own
frame and returns only a boolean.

Verified against home-assistant/core tag 2026.9.3 and the NUC10's 2026.10.4: see the script's docstring.
"""

import asyncio
import base64
import hashlib
import importlib.util
import json
import os
import re
import stat
import struct
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Self

import pytest
from helpers.env import load_env, require
from helpers.ha_client import HaClient, HaHttpError

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
SCRIPT = REPO_ROOT / "scripts" / "ha_add_anthropic.py"
# The script's worst case: flow start and submit (30 s each), its two 60 s waits
# with one poll's 10 s client timeout each, and ten 30 s subentry calls
# (list; read open, init, additional and delete; state; write open, init,
# additional and model).
SCRIPT_TIMEOUT_SECONDS = 540
DOMAIN = "anthropic"
ENTRY_PATH = "/api/config/config_entries/entry"
FLOW_PATH = "/api/config/config_entries/flow"
REGISTRY_LIST = "config/entity_registry/list"
DEVICE_LIST = "config/device_registry/list"
SUBENTRIES_LIST = "config_entries/subentries/list"
SUBENTRIES_DELETE = "config_entries/subentries/delete"
SUBENTRY_FLOW_PATH = "/api/config/config_entries/subentries/flow"
STATES_PATH = "/api/states/"
PROCESS_PATH = "/api/conversation/process"
KEY_SLICE = 8
# conversation.ConversationEntityFeature.CONTROL
CONTROL = 1

STUB_TOKEN = "stub-token-not-a-secret"
FAKE_KEY = "sk-ant-api03-FAKEkeyQ7vWm2Rt9Lp4Xz8Nc1Bh6Jd3Fs5Gk0Yu-fakeTAIL"
INVALID_KEY = "sk-ant-invalid"
ENTRY_ID = "01STUBANTHROPICENTRY000000"
FLOW_ID = "stubflow0123456789"
SUB_FLOW_ID = "stubsubflow"
CONVERSATION_SUBENTRY = "01STUBCONVERSATIONSUB00000"
AI_TASK_SUBENTRY = "01STUBAITASKSUB00000000000"
CONVERSATION_ENTITY = "conversation.claude_conversation"

# homeassistant/helpers/llm.py:50-53 at tag 2026.9.3, copied here independently
# of the script so that a drifted constant in the script fails a test.
HA_DEFAULT_PROMPT = (
    "You are a voice assistant for Home Assistant.\n"
    "Answer questions about the world truthfully.\n"
    "Respond simply and to the point in plain text.\n"
)
SPOKEN_SUFFIX = "\nAnswer in one or two short sentences suitable for speaking aloud. Do not use lists or markdown."
EXPECTED_PROMPT = HA_DEFAULT_PROMPT + SPOKEN_SUFFIX
# anthropic/config_flow.py:80-84: what a new entry's conversation subentry holds.
HA_DEFAULT_CONVERSATION = {"recommended": True, "llm_hass_api": ["assist"], "prompt": HA_DEFAULT_PROMPT}
# The subentry the script wrote before web search: on the NUC10 on 2026-11-06 it
# held exactly this, and Claude answered "who's the president of the United
# States?" with "I don't have information about current events after my training data".
PREVIOUS_TARGET = {"prompt": EXPECTED_PROMPT, "recommended": True}
# Web search is offered only off the recommended path: init (recommended false)
# -> additional -> model (anthropic/config_flow.py:222-536 at HA 2026.10.4).
# Every value but web_search is the integration's DEFAULT (anthropic/const.py:40-53),
# which the entity already applies to absent keys (entity.py:924), so only web search changes.
INIT_SUBMIT = {"prompt": EXPECTED_PROMPT, "recommended": False}
ADDITIONAL_SUBMIT = {"chat_model": "claude-haiku-4-5", "prompt_caching": "prompt"}
MODEL_SUBMIT = {
    "max_tokens": 3000,
    "thinking_budget": 1024,
    "code_execution": False,
    "web_search": True,
    "web_search_max_uses": 5,
    "user_location": False,
    "web_fetch": False,
    "web_fetch_max_uses": 5,
}
TARGET = {**INIT_SUBMIT, **ADDITIONAL_SUBMIT, **MODEL_SUBMIT}
# anthropic/const.py:40-53: the defaults HA's schema fills in for absent fields.
HA_ADDITIONAL_DEFAULTS = {"chat_model": "claude-haiku-4-5", "prompt_caching": "prompt"}
HA_MODEL_DEFAULTS = {**MODEL_SUBMIT, "web_search": False}


def _leaks(text: str, key: str) -> bool:
    """True if any ``KEY_SLICE``-character slice of ``key`` occurs in ``text``."""
    return any(key[i : i + KEY_SLICE] in text for i in range(len(key) - KEY_SLICE + 1))


def _real_key_leaked(text: str) -> bool:
    """Whether a slice of the host's real key or token is in ``text``. Neither leaves this frame."""
    env = load_env()
    return _leaks(text, require(env, "ANTHROPIC_API_KEY")) or _leaks(text, require(env, "HA_TOKEN"))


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


# --------------------------------------------------------------------------- stub


def _entry(state: str) -> dict[str, Any]:
    return {"entry_id": ENTRY_ID, "domain": DOMAIN, "title": "Claude", "state": state, "num_subentries": 2}


REGISTRY = [
    {
        "entity_id": CONVERSATION_ENTITY,
        "platform": DOMAIN,
        "config_entry_id": ENTRY_ID,
        "config_subentry_id": CONVERSATION_SUBENTRY,
    },
    {"entity_id": "ai_task.claude_ai_task", "platform": DOMAIN, "config_entry_id": ENTRY_ID},
    # Same platform, another entry: only the entry-id filter excludes it.
    {"entity_id": "conversation.claude_elsewhere", "platform": DOMAIN, "config_entry_id": "01OTHERANTHROPIC"},
    # Same entry id, another platform: only the platform filter excludes it.
    {"entity_id": "conversation.impostor", "platform": "ollama", "config_entry_id": ENTRY_ID},
    {"entity_id": "stt.faster_whisper", "platform": "wyoming", "config_entry_id": "01WYOMING"},
]
SECOND_CONVERSATION = {"entity_id": "conversation.claude_second", "platform": DOMAIN, "config_entry_id": ENTRY_ID}
# HaHttpError keeps the first 500 characters of a response body. This body puts
# the key's first 10 characters inside that cut and the rest outside it, so a
# redaction that replaces only the whole key would let a 10-character slice through.
ECHO_PAD = 490 - len('{"message": "')


class StubHa:
    """REST config-entry endpoints plus a WebSocket entity registry, on one port.

    ``mode`` is one of:

    - ``create``: no entry; the flow creates one, which reports
      ``setup_in_progress`` twice before ``loaded``;
    - ``bad_key``: no entry; the ``api_key`` step re-shows the form with
      ``authentication_error``;
    - ``echo_500``: no entry; the ``api_key`` step returns 500 with a body that
      echoes the submitted key, across the 500-character cut and again after it;
    - ``already_configured``: no entry listed; the ``api_key`` step aborts
      ``already_configured`` and the entry appears (another run won the race);
    - ``existing``: one loaded entry exists;
    - ``two_entries``: two loaded entries exist;
    - ``two_conversations``: one loaded entry with two conversation entities;
    - ``stuck``: one entry stays in ``setup_retry``.

    Once an entry exists, its conversation subentry holds ``subentry_data``
    (HA's default, device control on, unless given) and ``sub_mode`` is one of:

    - ``normal``: the reconfigure flow behaves as HA 2026.10.4's does: with
      ``recommended`` false, ``init`` goes on to ``additional`` and then
      ``model``, whose submit stores the options;
    - ``not_loaded``: opening the flow aborts ``entry_not_loaded``;
    - ``submit_form``: a submit re-shows the form with an error, leaving the flow open;
    - ``model_not_found``: the ``additional`` submit re-shows its form with
      ``errors.chat_model = "model_not_found"``;
    - ``no_web_search``: the ``model`` form has no ``web_search`` field;
    - ``features_stuck``: the state keeps ``CONTROL`` whatever is written;
    - ``open_500_echo``: opening the flow returns 500 with a body echoing ``FAKE_KEY``;
    - ``two_subentries``: the entry lists two conversation subentries.
    """

    def __init__(self, mode: str, subentry_data: dict[str, Any] | None = None, sub_mode: str = "normal"):
        self.mode = mode
        self.sub_mode = sub_mode
        self.subentry_data = dict(HA_DEFAULT_CONVERSATION if subentry_data is None else subentry_data)
        self.writes: list[dict[str, Any]] = []
        self.open_flows: set[str] = set()
        # flow id -> (step id, the flow's options), as config_flow.py keeps self.options.
        self.flow_steps: dict[str, tuple[str, dict[str, Any]]] = {}
        self._flow_count = 0
        # After a write the state keeps its old supported_features for this many reads.
        self._stale_reads = 0
        self._stale_features = 0
        self._generation = 0
        # Reads of the re-added entity's state after a write.
        self.reloaded_reads = 0
        self.requests: list[tuple[str, str, Any]] = []
        self.ws_types: list[str] = []
        self.entries: list[dict[str, Any]] = []
        self.registry = list(REGISTRY)
        if mode in ("existing", "two_entries", "two_conversations"):
            self.entries = [_entry("loaded")]
        if mode == "two_entries":
            self.entries.append({**_entry("loaded"), "entry_id": "01SECONDANTHROPIC"})
        if mode == "two_conversations":
            self.registry.append(SECOND_CONVERSATION)
        if mode == "stuck":
            self.entries = [{**_entry("setup_retry"), "reason": "stub: models.list failed"}]
        self._pending_states: list[str] = []
        self._lock = threading.Lock()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def _body(self) -> Any:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                return json.loads(raw) if raw else None

            def _json(self, status: int, payload: Any) -> None:
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _handle(self, method: str) -> None:
                body = self._body() if method == "POST" else None
                with stub._lock:
                    stub.requests.append((method, self.path, body))
                if self.headers.get("Authorization") != f"Bearer {STUB_TOKEN}":
                    self._json(401, {"message": "401: Unauthorized"})
                    return
                status, payload = stub.respond(method, self.path, body)
                self._json(status, payload)

            def do_GET(self) -> None:
                if self.path == "/api/websocket":
                    with stub._lock:
                        stub.requests.append(("GET", self.path, None))
                    stub.websocket(self)
                    return
                self._handle("GET")

            def do_POST(self) -> None:
                self._handle("POST")

            def do_DELETE(self) -> None:
                self._handle("DELETE")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def respond(self, method: str, path: str, body: Any) -> tuple[int, Any]:
        with self._lock:
            if method == "GET" and path == f"{ENTRY_PATH}?domain={DOMAIN}":
                if self.entries and self._pending_states:
                    self.entries[0]["state"] = self._pending_states.pop(0)
                return 200, [dict(entry) for entry in self.entries]
            if method == "POST" and path == FLOW_PATH and body == {"handler": DOMAIN}:
                return 200, self._form(errors=None)
            if method == "POST" and path == f"{FLOW_PATH}/{FLOW_ID}":
                if self.mode == "bad_key":
                    return 200, self._form(errors={"base": "authentication_error"})
                if self.mode == "echo_500":
                    submitted = body["api_key"]
                    return 500, {"message": "x" * ECHO_PAD + submitted + " again " + submitted}
                if self.mode == "already_configured":
                    self.entries = [_entry("loaded")]
                    return 200, {"type": "abort", "flow_id": FLOW_ID, "handler": DOMAIN, "reason": "already_configured"}
                self.entries = [_entry("setup_in_progress")]
                self._pending_states = ["setup_in_progress", "loaded"]
                return 200, {
                    "type": "create_entry",
                    "flow_id": FLOW_ID,
                    "handler": DOMAIN,
                    "title": "Claude",
                    "result": _entry("setup_in_progress"),
                }
            if method == "DELETE" and path == f"{FLOW_PATH}/{FLOW_ID}":
                return 200, {"message": "Flow aborted"}
            if self.entries and path == f"{STATES_PATH}{CONVERSATION_ENTITY}" and method == "GET":
                value, attributes, last_updated = self._state()
                return 200, {
                    "entity_id": CONVERSATION_ENTITY,
                    "state": value,
                    "attributes": {"friendly_name": "Claude conversation", **attributes},
                    "last_updated": last_updated,
                }
            if self.entries and path == SUBENTRY_FLOW_PATH and method == "POST":
                return self._open_subentry_flow(body)
            if path.startswith(SUBENTRY_FLOW_PATH + "/"):
                flow_id = path.rsplit("/", 1)[1]
                if flow_id not in self.open_flows:
                    return 404, {"message": "Invalid flow specified"}
                if method == "DELETE":
                    self.open_flows.discard(flow_id)
                    return 200, {"message": "Flow aborted"}
                if method == "POST":
                    return self._submit_subentry_flow(flow_id, body)
        return 404, {"message": f"stub: no route for {method} {path}"}

    def _features_now(self) -> int:
        if self.sub_mode == "features_stuck":
            return CONTROL
        # anthropic/conversation.py:47-50: CONTROL iff the subentry's llm_hass_api is truthy.
        return CONTROL if self.subentry_data.get("llm_hass_api") else 0

    def _state(self) -> tuple[str, dict[str, Any], str]:
        """(state, attributes, last_updated) of the conversation entity.

        After a write: one read of the old live state, then the placeholder HA
        writes while the entry is unloaded (``helpers/entity.py:1483-1502``,
        ``entity_registry.py:443-468``: ``unavailable``, ``restored``, the
        registry's old ``supported_features``, a new ``last_updated``), then
        the re-added entity's state with another new ``last_updated``.
        """
        if self._stale_reads > 0:
            self._stale_reads -= 1
            if self._stale_reads == 1:
                stamp = f"2026-09-26T00:00:{self._generation:02d}+00:00"
                self._generation += 1
                return "unknown", {"supported_features": self._stale_features}, stamp
            stamp = f"2026-09-26T00:00:{self._generation:02d}+00:00"
            self._generation += 1
            return "unavailable", {"restored": True, "supported_features": self._stale_features}, stamp
        stamp = f"2026-09-26T00:00:{self._generation:02d}+00:00"
        if self.writes:
            self.reloaded_reads += 1
        return "unknown", {"supported_features": self._features_now()}, stamp

    def _open_subentry_flow(self, body: Any) -> tuple[int, Any]:
        if body != {"handler": [ENTRY_ID, "conversation"], "subentry_id": CONVERSATION_SUBENTRY}:
            return 400, {"message": f"stub: unexpected subentry flow start {body!r}"}
        if self.sub_mode == "open_500_echo":
            # The token first, inside the 500-character cut; the key across the cut.
            pad = "x" * (ECHO_PAD - len(STUB_TOKEN) - 1)
            return 500, {"message": STUB_TOKEN + " " + pad + FAKE_KEY + " again " + FAKE_KEY}
        handler = [ENTRY_ID, "conversation"]
        if self.sub_mode == "not_loaded":
            return 200, {"type": "abort", "flow_id": "stubabort", "handler": handler, "reason": "entry_not_loaded"}
        self._flow_count += 1
        flow_id = f"{SUB_FLOW_ID}{self._flow_count}"
        self.open_flows.add(flow_id)
        # config_flow.py:215-220: reconfigure copies the subentry's data into the options.
        self.flow_steps[flow_id] = ("init", dict(self.subentry_data))
        return 200, self._subentry_form(flow_id, errors=None)

    @staticmethod
    def _field(name: str, default: Any, kind: str, options: dict[str, Any]) -> dict[str, Any]:
        field: dict[str, Any] = {"name": name, "required": False, "optional": True, "default": default}
        if kind == "boolean":
            field["type"] = "boolean"
        elif kind == "integer":
            field["type"] = "integer"
        else:
            field["selector"] = {"select": {"options": [default]}}
        # data_entry_flow.py add_suggested_values_to_schema: a suggested_value per key in the options.
        if name in options:
            field["description"] = {"suggested_value": options[name]}
        return field

    def _step_form(self, flow_id: str, step: str, options: dict[str, Any], errors: dict[str, str] | None) -> dict:
        if step == "additional":
            schema = [
                self._field(name, default, "select", options) for name, default in HA_ADDITIONAL_DEFAULTS.items()
            ]
        else:
            schema = [
                self._field(name, default, "boolean" if isinstance(default, bool) else "integer", options)
                for name, default in HA_MODEL_DEFAULTS.items()
                if not (self.sub_mode == "no_web_search" and name.startswith("web_search"))
            ]
        return {
            "type": "form",
            "flow_id": flow_id,
            "handler": [ENTRY_ID, "conversation"],
            "data_schema": schema,
            "errors": errors or {},
            "description_placeholders": None,
            "last_step": step == "model" or None,
            "preview": None,
            "step_id": step,
        }

    def _store(self, flow_id: str, data: dict[str, Any]) -> tuple[int, Any]:
        """``async_update_and_abort``: the subentry's data becomes ``data``; a change reloads the entry."""
        self.open_flows.discard(flow_id)
        self.flow_steps.pop(flow_id, None)
        if data != self.subentry_data:
            # config_entries.py:2752-2761 then anthropic/__init__.py:62-66: a changed
            # subentry fires the update listener, which reloads the entry.
            self._stale_features = self._features_now()
            self._stale_reads = 2
            self.subentry_data = data
            self._pending_states = ["setup_in_progress", "loaded"]
        self.writes.append(data)
        return 200, {
            "type": "abort",
            "flow_id": flow_id,
            "handler": [ENTRY_ID, "conversation"],
            "reason": "reconfigure_successful",
            "description_placeholders": None,
        }

    def _subentry_form(self, flow_id: str, errors: dict[str, str] | None) -> dict[str, Any]:
        """The reconfigure form as ``anthropic/config_flow.py:255-305`` serializes it."""
        data = self.subentry_data
        prompt: dict[str, Any] = {"selector": {"template": {}}, "name": "prompt", "required": False, "optional": True}
        apis: dict[str, Any] = {
            "selector": {"select": {"options": [{"label": "Assist", "value": "assist"}], "multiple": True}},
            "name": "llm_hass_api",
            "required": False,
            "optional": True,
        }
        recommended: dict[str, Any] = {
            "type": "boolean",
            "name": "recommended",
            "required": True,
            "default": data.get("recommended", False),
        }
        # data_entry_flow.py:668-703: a suggested_value for every key present in the options.
        for field in (prompt, apis, recommended):
            if field["name"] in data:
                field["description"] = {"suggested_value": data[field["name"]]}
        return {
            "type": "form",
            "flow_id": flow_id,
            "handler": [ENTRY_ID, "conversation"],
            "data_schema": [prompt, apis, recommended],
            "errors": errors,
            "description_placeholders": None,
            "last_step": None,
            "preview": None,
            "step_id": "init",
        }

    def _submit_subentry_flow(self, flow_id: str, body: Any) -> tuple[int, Any]:
        step, options = self.flow_steps[flow_id]
        if step == "init":
            if self.sub_mode == "submit_form":
                return 200, self._subentry_form(flow_id, errors={"base": "unknown"})
            data = dict(body)
            # anthropic/config_flow.py:274-275
            if data.get("llm_hass_api") is None:
                data.pop("llm_hass_api", None)
            if data.get("recommended"):
                # config_flow.py:277-288: the submitted input becomes the whole data.
                return self._store(flow_id, data)
            # config_flow.py:289-297: options take the input, an unsubmitted llm_hass_api
            # is dropped, and the flow goes on to the "additional" step.
            options.update(data)
            if "llm_hass_api" not in data:
                options.pop("llm_hass_api", None)
            self.flow_steps[flow_id] = ("additional", options)
            return 200, self._step_form(flow_id, "additional", options, errors=None)
        allowed = HA_ADDITIONAL_DEFAULTS if step == "additional" else self._model_fields()
        extra = sorted(set(body) - set(allowed))
        if extra:
            # voluptuous rejects keys the step's schema does not have.
            return 400, {"message": f"Schema validation failed: extra keys not allowed {extra}"}
        if step == "additional":
            if self.sub_mode == "model_not_found":
                return 200, self._step_form(flow_id, "additional", options, errors={"chat_model": "model_not_found"})
            # The schema fills each absent optional field with its default (config_flow.py:314-331).
            options.update({**HA_ADDITIONAL_DEFAULTS, **body})
            self.flow_steps[flow_id] = ("model", options)
            return 200, self._step_form(flow_id, "model", options, errors=None)
        options.update({**self._model_fields(), **body})
        return self._store(flow_id, options)

    def _model_fields(self) -> dict[str, Any]:
        return {
            name: default
            for name, default in HA_MODEL_DEFAULTS.items()
            if not (self.sub_mode == "no_web_search" and name.startswith("web_search"))
        }

    def subentries(self) -> list[dict[str, Any]]:
        rows = [
            {"subentry_id": CONVERSATION_SUBENTRY, "subentry_type": "conversation", "title": "Claude conversation"},
            {"subentry_id": AI_TASK_SUBENTRY, "subentry_type": "ai_task_data", "title": "Claude AI Task"},
        ]
        if self.sub_mode == "two_subentries":
            rows.append({"subentry_id": "01STUBSECONDCONV", "subentry_type": "conversation", "title": "Second"})
        return [{**row, "unique_id": None} for row in rows]

    @staticmethod
    def _form(errors: dict[str, str] | None) -> dict[str, Any]:
        return {
            "type": "form",
            "flow_id": FLOW_ID,
            "handler": DOMAIN,
            "step_id": "user",
            "data_schema": [{"name": "api_key", "required": True, "type": "string"}],
            "errors": errors,
            "description_placeholders": {"instructions_url": "https://example.invalid"},
            "last_step": None,
            "preview": None,
        }

    # A minimal RFC 6455 server: text frames, masked client frames, close.
    def websocket(self, handler: BaseHTTPRequestHandler) -> None:
        key = handler.headers["Sec-WebSocket-Key"]
        accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        ).decode()
        handler.send_response(101)
        handler.send_header("Upgrade", "websocket")
        handler.send_header("Connection", "Upgrade")
        handler.send_header("Sec-WebSocket-Accept", accept)
        handler.end_headers()
        handler.wfile.flush()
        handler.close_connection = True

        def send(opcode: int, data: bytes) -> None:
            size = len(data)
            if size < 126:
                header = struct.pack("!BB", 0x80 | opcode, size)
            elif size < 65536:
                header = struct.pack("!BBH", 0x80 | opcode, 126, size)
            else:
                header = struct.pack("!BBQ", 0x80 | opcode, 127, size)
            handler.wfile.write(header + data)
            handler.wfile.flush()

        def recv() -> tuple[int, bytes]:
            first, second = handler.rfile.read(2)
            size = second & 0x7F
            if size == 126:
                (size,) = struct.unpack("!H", handler.rfile.read(2))
            elif size == 127:
                (size,) = struct.unpack("!Q", handler.rfile.read(8))
            mask = handler.rfile.read(4) if second & 0x80 else b"\0\0\0\0"
            payload = handler.rfile.read(size)
            return first & 0x0F, bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

        send(0x1, json.dumps({"type": "auth_required"}).encode())
        opcode, data = recv()
        if json.loads(data).get("access_token") != STUB_TOKEN:
            send(0x1, json.dumps({"type": "auth_invalid", "message": "bad token"}).encode())
            return
        send(0x1, json.dumps({"type": "auth_ok"}).encode())
        while True:
            opcode, data = recv()
            if opcode == 0x8:
                send(0x8, data[:2])
                return
            if opcode != 0x1:
                continue
            message = json.loads(data)
            with self._lock:
                self.ws_types.append(message["type"])
                registry = self.registry if self.entries else []
            if message["type"] == REGISTRY_LIST:
                result = {"id": message["id"], "type": "result", "success": True, "result": registry}
            elif message["type"] == SUBENTRIES_LIST and message.get("entry_id") == ENTRY_ID and self.entries:
                result = {"id": message["id"], "type": "result", "success": True, "result": self.subentries()}
            else:
                result = {"id": message["id"], "type": "result", "success": True, "result": None}
            send(0x1, json.dumps(result).encode())

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(10)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def calls(self, method: str, path: str) -> list[Any]:
        return [body for m, p, body in self.requests if m == method and p == path]

    def subentry_calls(self) -> list[tuple[str, str]]:
        """(method, path) of every subentry-flow request, flow ids replaced by ``<id>``."""
        return [
            (m, re.sub(rf"/{SUB_FLOW_ID}\d+$", "/<id>", p)) for m, p, _ in self.requests if p.startswith(SUBENTRY_FLOW_PATH)
        ]


def _assert_nothing_removed(stub: StubHa) -> None:
    """No entry or subentry deletion was requested, and no subentry flow was left open."""
    assert [p for m, p, _ in stub.requests if m == "DELETE" and p.startswith(ENTRY_PATH)] == []
    assert SUBENTRIES_DELETE not in stub.ws_types
    assert stub.open_flows == set()


class ProcessEnv(dict):
    """A copy of ``os.environ`` whose ``repr`` names only the keys."""

    def __repr__(self) -> str:
        return f"ProcessEnv(keys={sorted(self)!r})"


def _stub_env(tmp_path: Path, key: str) -> ProcessEnv:
    """A process environment whose data root holds a token-free ``.env`` with ``key``.

    The data root also holds an unreadable ``homeassistant/.storage/core.config_entries``:
    the script must never open HA's entry store, and would fail if it tried.
    """
    (tmp_path / ".env").write_text(f"HA_URL=http://127.0.0.1:1\nHA_TOKEN=\nANTHROPIC_API_KEY={key}\n")
    store = tmp_path / "homeassistant" / ".storage" / "core.config_entries"
    store.parent.mkdir(parents=True)
    store.write_text("{}")
    store.chmod(0)
    env = ProcessEnv(
        {k: v for k, v in os.environ.items() if k not in ("HA_URL", "HA_TOKEN", "ANTHROPIC_API_KEY")}
    )
    env["HOME_AI_DATA"] = str(tmp_path)
    return env


@pytest.fixture
def stub_env(tmp_path) -> ProcessEnv:
    yield _stub_env(tmp_path, FAKE_KEY)
    (tmp_path / "homeassistant" / ".storage" / "core.config_entries").chmod(stat.S_IRUSR | stat.S_IWUSR)


def test_stub_create_path_creates_entry(stub_env):
    with StubHa("create") as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub requests: {[(m, p) for m, p, _ in stub.requests]}")

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode == 0
    assert stub.calls("POST", FLOW_PATH) == [{"handler": DOMAIN}]
    submitted = stub.calls("POST", f"{FLOW_PATH}/{FLOW_ID}")
    assert len(submitted) == 1
    assert sorted(submitted[0]) == ["api_key"]
    assert (submitted[0]["api_key"] == FAKE_KEY) is True
    assert stub.calls("DELETE", f"{FLOW_PATH}/{FLOW_ID}") == []
    assert REGISTRY_LIST in stub.ws_types
    # A new entry's subentry grants device control; the same run turns it off.
    assert stub.writes == [TARGET]
    _assert_nothing_removed(stub)

    reported = json.loads(proc.stdout)
    assert reported == {
        "entry_id": ENTRY_ID,
        "title": "Claude",
        "created": True,
        "state": "loaded",
        "conversation_entity": CONVERSATION_ENTITY,
        "updated": True,
    }


def test_stub_bad_key_exits_nonzero_and_cancels_flow(stub_env):
    with StubHa("bad_key") as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub requests: {[(m, p) for m, p, _ in stub.requests]}")

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "ANTHROPIC_API_KEY" in proc.stderr
    assert "authentication_error" in proc.stderr
    assert "invalid" in proc.stderr
    assert len(stub.calls("POST", f"{FLOW_PATH}/{FLOW_ID}")) == 1
    # The re-shown form leaves the flow in progress; the script cancels it.
    assert len(stub.calls("DELETE", f"{FLOW_PATH}/{FLOW_ID}")) == 1


def test_stub_error_body_echoing_the_key_is_redacted(stub_env):
    with StubHa("echo_500") as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub requests: {[(m, p) for m, p, _ in stub.requests]}")

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "HaHttpError" in proc.stderr
    assert "<redacted>" in proc.stderr
    # The 500 leaves the flow in progress; the script cancels it.
    assert len(stub.calls("DELETE", f"{FLOW_PATH}/{FLOW_ID}")) == 1


def test_stub_already_configured_race_reports_existing(stub_env):
    with StubHa("already_configured") as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub requests: {[(m, p) for m, p, _ in stub.requests]}")

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode == 0
    reported = json.loads(proc.stdout)
    assert reported["created"] is False
    assert reported["entry_id"] == ENTRY_ID
    assert reported["conversation_entity"] == CONVERSATION_ENTITY
    assert reported["updated"] is True
    _assert_nothing_removed(stub)


def test_stub_two_entries_fail_without_a_flow(stub_env):
    with StubHa("two_entries") as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub requests: {[(m, p) for m, p, _ in stub.requests]}")

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "2 anthropic entries" in proc.stderr
    assert [p for m, p, _ in stub.requests if p.startswith(FLOW_PATH)] == []


def test_stub_two_conversation_entities_fail(stub_env):
    started = time.monotonic()
    with StubHa("two_conversations") as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    elapsed = time.monotonic() - started

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert CONVERSATION_ENTITY in proc.stderr
    assert SECOND_CONVERSATION["entity_id"] in proc.stderr
    # Ambiguity is reported at once, not after the 60 s wait.
    assert elapsed < 30, elapsed
    assert [m for m, _, _ in stub.requests if m != "GET"] == []


def _load_script_module():
    spec = importlib.util.spec_from_file_location("ha_add_anthropic", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stub_entry_not_loaded_fails_after_bounded_wait(tmp_path, monkeypatch, capsys):
    script = _load_script_module()
    (tmp_path / ".env").write_text(f"HA_URL=http://127.0.0.1:1\nHA_TOKEN=\nANTHROPIC_API_KEY={FAKE_KEY}\n")
    for name in ("HA_URL", "HA_TOKEN", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME_AI_DATA", str(tmp_path))
    monkeypatch.setattr(script, "WAIT_SECONDS", 2.0)
    monkeypatch.setattr(script, "POLL_SECONDS", 0.2)

    started = time.monotonic()
    with StubHa("stuck") as stub:
        code = script.main(["--url", stub.url, "--token", STUB_TOKEN])
    elapsed = time.monotonic() - started
    out, err = capsys.readouterr()
    print(f"main exit={code} elapsed={elapsed:.1f}s stderr={err.strip()}")

    assert _leaks(out + err, FAKE_KEY) is False
    assert code != 0
    assert out == ""
    assert "setup_retry" in err
    assert "stub: models.list failed" in err
    assert 2.0 <= elapsed < 10, elapsed
    assert [m for m, _, _ in stub.requests if m != "GET"] == []


def test_stub_malformed_env_line_is_not_echoed(tmp_path):
    env = _stub_env(tmp_path, FAKE_KEY[:20])
    # A key wrapped onto a second line: that line is not KEY=VALUE, and
    # helpers.env's error message quotes it.
    with (tmp_path / ".env").open("a") as handle:
        handle.write(FAKE_KEY[20:] + "\n")
    try:
        with StubHa("create") as stub:
            proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=env)
    finally:
        (tmp_path / "homeassistant" / ".storage" / "core.config_entries").chmod(stat.S_IRUSR | stat.S_IWUSR)

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "line 4" in proc.stderr
    assert stub.requests == []


def test_stub_existing_entry_at_target_starts_no_flow_and_writes_nothing(stub_env):
    with StubHa("existing", subentry_data=TARGET) as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub requests: {[(m, p) for m, p, _ in stub.requests]}")

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode == 0
    assert [p for m, p, _ in stub.requests if p.startswith(FLOW_PATH)] == []
    # The read: one reconfigure flow walked to its model form (init and additional
    # submitted with the values they suggest, which stores nothing) and deleted there.
    assert stub.subentry_calls() == [
        ("POST", SUBENTRY_FLOW_PATH),
        ("POST", f"{SUBENTRY_FLOW_PATH}/<id>"),
        ("POST", f"{SUBENTRY_FLOW_PATH}/<id>"),
        ("DELETE", f"{SUBENTRY_FLOW_PATH}/<id>"),
    ]
    submitted = [body for m, p, body in stub.requests if m == "POST" and p.startswith(SUBENTRY_FLOW_PATH + "/")]
    assert submitted == [INIT_SUBMIT, ADDITIONAL_SUBMIT]
    assert [(m, p) for m, p, _ in stub.requests if m != "GET" and not p.startswith(SUBENTRY_FLOW_PATH)] == []
    assert stub.writes == []
    _assert_nothing_removed(stub)

    reported = json.loads(proc.stdout)
    assert reported == {
        "entry_id": ENTRY_ID,
        "title": "Claude",
        "created": False,
        "state": "loaded",
        "conversation_entity": CONVERSATION_ENTITY,
        "updated": False,
    }


def test_stub_default_subentry_is_rewritten_answer_only(stub_env):
    with StubHa("existing") as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub requests: {[(m, p) for m, p, _ in stub.requests]}")

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode == 0
    # Read (open, delete: recommended is on, so the init form already differs), then
    # write (open, then init, additional and model submitted): the model submit ends the flow.
    assert stub.subentry_calls() == [
        ("POST", SUBENTRY_FLOW_PATH),
        ("DELETE", f"{SUBENTRY_FLOW_PATH}/<id>"),
        ("POST", SUBENTRY_FLOW_PATH),
        ("POST", f"{SUBENTRY_FLOW_PATH}/<id>"),
        ("POST", f"{SUBENTRY_FLOW_PATH}/<id>"),
        ("POST", f"{SUBENTRY_FLOW_PATH}/<id>"),
    ]
    submitted = [body for m, p, body in stub.requests if m == "POST" and p.startswith(SUBENTRY_FLOW_PATH + "/")]
    # No llm_hass_api key at all: config_flow.py:290-295 then drops device control.
    assert submitted == [INIT_SUBMIT, ADDITIONAL_SUBMIT, MODEL_SUBMIT]
    assert stub.subentry_data == TARGET
    # The script waited past the old state and the unload placeholder to the re-added entity.
    assert stub.reloaded_reads >= 1
    assert stub._features_now() == 0
    _assert_nothing_removed(stub)
    assert json.loads(proc.stdout)["updated"] is True


@pytest.mark.parametrize(
    "current",
    [
        pytest.param({"recommended": True, "prompt": EXPECTED_PROMPT + SPOKEN_SUFFIX}, id="grown-prompt"),
        pytest.param({"recommended": True, "prompt": "Be terse."}, id="other-prompt"),
        pytest.param({"recommended": True}, id="no-prompt"),
        pytest.param({"recommended": False, "prompt": EXPECTED_PROMPT}, id="not-recommended"),
        pytest.param({"recommended": True, "prompt": EXPECTED_PROMPT, "llm_hass_api": []}, id="empty-api-list"),
        pytest.param({"recommended": True, "prompt": EXPECTED_PROMPT, "llm_hass_api": ["assist"]}, id="control-on"),
        pytest.param(PREVIOUS_TARGET, id="answer-only-without-web-search"),
        pytest.param({**TARGET, "web_search": False}, id="web-search-off"),
        pytest.param({**TARGET, "chat_model": "claude-sonnet-4-6"}, id="other-model"),
        pytest.param({**TARGET, "web_fetch": True}, id="web-fetch-on"),
        pytest.param({**TARGET, "llm_hass_api": ["assist"]}, id="target-with-control"),
        pytest.param({k: v for k, v in TARGET.items() if k != "web_search_max_uses"}, id="max-uses-absent"),
    ],
)
def test_stub_prompt_is_written_whole_not_appended(stub_env, current):
    with StubHa("existing", subentry_data=current) as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode == 0
    assert stub.writes == [TARGET]
    assert stub.subentry_data["prompt"] == EXPECTED_PROMPT
    # The script returned only after reading the re-added entity's state, past the old
    # state and the unload placeholder, even where CONTROL was already off before the write.
    assert stub.reloaded_reads >= 1
    _assert_nothing_removed(stub)
    assert json.loads(proc.stdout)["updated"] is True


def test_stub_entry_not_loaded_abort_fails_without_writing(stub_env):
    with StubHa("existing", sub_mode="not_loaded") as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub requests: {[(m, p) for m, p, _ in stub.requests]}")

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "entry_not_loaded" in proc.stderr
    assert stub.subentry_calls() == [("POST", SUBENTRY_FLOW_PATH)]
    assert stub.writes == []
    _assert_nothing_removed(stub)


def test_stub_rejected_submit_cancels_flow(stub_env):
    with StubHa("existing", sub_mode="submit_form") as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub requests: {[(m, p) for m, p, _ in stub.requests]}")

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "unknown" in proc.stderr
    assert stub.subentry_calls()[-1] == ("DELETE", f"{SUBENTRY_FLOW_PATH}/<id>")
    assert stub.writes == []
    _assert_nothing_removed(stub)


def test_stub_model_not_found_cancels_flow_without_writing(stub_env):
    with StubHa("existing", sub_mode="model_not_found") as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub requests: {[(m, p) for m, p, _ in stub.requests]}")

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "model_not_found" in proc.stderr
    # The re-shown additional form leaves the flow open; the script cancels it.
    assert stub.subentry_calls()[-1] == ("DELETE", f"{SUBENTRY_FLOW_PATH}/<id>")
    assert stub.writes == []
    _assert_nothing_removed(stub)


def test_stub_model_form_without_web_search_fails_without_submitting_it(stub_env):
    with StubHa("existing", sub_mode="no_web_search") as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub requests: {[(m, p) for m, p, _ in stub.requests]}")

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "web_search" in proc.stderr
    submitted = [body for m, p, body in stub.requests if m == "POST" and p.startswith(SUBENTRY_FLOW_PATH + "/")]
    # Init and additional only: the model step is never submitted with fields it lacks.
    assert submitted == [INIT_SUBMIT, ADDITIONAL_SUBMIT]
    assert stub.subentry_calls()[-1] == ("DELETE", f"{SUBENTRY_FLOW_PATH}/<id>")
    assert stub.writes == []
    _assert_nothing_removed(stub)


def test_stub_subentry_error_body_echoing_the_key_is_redacted(stub_env):
    with StubHa("existing", sub_mode="open_500_echo") as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert _leaks(proc.stdout + proc.stderr, STUB_TOKEN) is False
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "HaHttpError" in proc.stderr
    assert "<redacted>" in proc.stderr
    assert stub.writes == []
    _assert_nothing_removed(stub)


def test_stub_two_conversation_subentries_fail_without_a_flow(stub_env):
    with StubHa("existing", sub_mode="two_subentries") as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert CONVERSATION_SUBENTRY in proc.stderr
    assert "01STUBSECONDCONV" in proc.stderr
    assert stub.subentry_calls() == []
    _assert_nothing_removed(stub)


def test_stub_control_never_clearing_fails_after_bounded_wait(tmp_path, monkeypatch, capsys):
    script = _load_script_module()
    (tmp_path / ".env").write_text(f"HA_URL=http://127.0.0.1:1\nHA_TOKEN=\nANTHROPIC_API_KEY={FAKE_KEY}\n")
    for name in ("HA_URL", "HA_TOKEN", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME_AI_DATA", str(tmp_path))
    monkeypatch.setattr(script, "WAIT_SECONDS", 2.0)
    monkeypatch.setattr(script, "POLL_SECONDS", 0.2)

    started = time.monotonic()
    with StubHa("existing", sub_mode="features_stuck") as stub:
        code = script.main(["--url", stub.url, "--token", STUB_TOKEN])
    elapsed = time.monotonic() - started
    out, err = capsys.readouterr()
    print(f"main exit={code} elapsed={elapsed:.1f}s stderr={err.strip()}")

    assert _leaks(out + err, FAKE_KEY) is False
    assert code != 0
    assert out == ""
    assert "supported_features=1" in err
    assert 2.0 <= elapsed < 10, elapsed
    assert stub.writes == [TARGET]
    _assert_nothing_removed(stub)


def test_script_prompt_is_the_pinned_default_plus_suffix():
    script = _load_script_module()
    assert script.PROMPT == EXPECTED_PROMPT


def test_stub_empty_key_fails_naming_c0_0(tmp_path):
    env = _stub_env(tmp_path, "")
    try:
        with StubHa("create") as stub:
            proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=env)
    finally:
        (tmp_path / "homeassistant" / ".storage" / "core.config_entries").chmod(stat.S_IRUSR | stat.S_IWUSR)

    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "ANTHROPIC_API_KEY" in proc.stderr
    assert "C0.0" in proc.stderr
    # The key is checked before Home Assistant is contacted at all.
    assert stub.requests == []
    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False


def test_script_has_no_key_flag():
    proc = _run_script("--help")
    assert proc.returncode == 0
    assert "--url" in proc.stdout
    assert "--token" in proc.stdout
    assert "key" not in proc.stdout.replace("ANTHROPIC_API_KEY", "").lower()


def test_leaks_detects_a_slice():
    """Control for the leak assertion: an embedded slice is found, a near miss is not."""
    assert _leaks(f"error: {FAKE_KEY[10:20]} rejected", FAKE_KEY) is True
    assert _leaks(f"error: {FAKE_KEY[10:17]} rejected", FAKE_KEY) is False


# --------------------------------------------------------------------------- stack


@pytest.fixture(scope="module")
def ha() -> HaClient:
    # ``Env``'s repr names keys only (C1.0); the client's repr redacts the token.
    return HaClient.from_env(load_env())


def _anthropic_entries(client: HaClient) -> list[dict]:
    entries = client.get(f"{ENTRY_PATH}?domain={DOMAIN}")
    # The domain filter is server-side; re-check it.
    assert all(entry["domain"] == DOMAIN for entry in entries), [e["domain"] for e in entries]
    return entries


def _snapshot(entries: list[dict]) -> list[tuple]:
    return sorted(
        (e["entry_id"], e["created_at"], e["modified_at"], e["state"], e["num_subentries"]) for e in entries
    )


def _run_live() -> tuple[int, str]:
    """Run the script against the host's HA; return (exit status, stdout).

    The output is checked for a slice of the real key before anything is printed
    or returned, and the ``CompletedProcess`` never reaches the calling test's
    frame, so neither a failing assertion's introspection nor ``--showlocals``
    can show raw output.
    """
    try:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT)],
            check=False,
            capture_output=True,
            text=True,
            timeout=SCRIPT_TIMEOUT_SECONDS,
            cwd=REPO_ROOT,
        )
    except subprocess.TimeoutExpired:
        # The exception holds the partial output; it is dropped unprinted.
        timed_out = True
    else:
        timed_out = False
    if timed_out:
        pytest.fail(f"script did not finish in {SCRIPT_TIMEOUT_SECONDS} s (output withheld)")
    leaked = _real_key_leaked(proc.stdout + proc.stderr)
    code = proc.returncode
    out = "" if leaked else proc.stdout
    err = "" if leaked else proc.stderr
    del proc
    if leaked:
        pytest.fail("script output withheld: it contains a slice of ANTHROPIC_API_KEY or HA_TOKEN")
    print(f"script exit={code}")
    print(f"script stdout: {out.strip()}")
    print(f"script stderr: {err.strip()}")
    return code, out


def _conversation_entities(client: HaClient, entry_id: str) -> list[str]:
    registry = asyncio.run(client.ws_call(REGISTRY_LIST))
    return sorted(
        item["entity_id"]
        for item in registry
        if item["platform"] == DOMAIN
        and item["config_entry_id"] == entry_id
        and item["entity_id"].startswith("conversation.")
    )


@pytest.mark.stack
def test_script_leaves_one_loaded_entry(ha):
    others_before = {e["entry_id"] for e in ha.get(ENTRY_PATH) if e["domain"] != DOMAIN}

    code, out = _run_live()
    assert code == 0

    entries = _anthropic_entries(ha)
    for entry in entries:
        print(f"entry {entry['entry_id']} title={entry['title']!r} state={entry['state']!r}")
    assert len(entries) == 1
    assert entries[0]["state"] == "loaded"

    reported = json.loads(out)
    assert reported["entry_id"] == entries[0]["entry_id"]
    assert reported["state"] == "loaded"
    assert isinstance(reported["created"], bool)
    assert isinstance(reported["updated"], bool)
    assert _conversation_entities(ha, entries[0]["entry_id"]) == [reported["conversation_entity"]]
    state = ha.get(f"/api/states/{reported['conversation_entity']}")
    assert state["state"] != "unavailable"
    assert {e["entry_id"] for e in ha.get(ENTRY_PATH) if e["domain"] != DOMAIN} == others_before


def _only_entry_id(client: HaClient) -> str:
    entries = _anthropic_entries(client)
    assert len(entries) == 1, [e["entry_id"] for e in entries]
    assert entries[0]["state"] == "loaded"
    return entries[0]["entry_id"]


def _conversation_registry_item(client: HaClient, entry_id: str) -> dict:
    registry = asyncio.run(client.ws_call(REGISTRY_LIST))
    items = [
        item
        for item in registry
        if item["platform"] == DOMAIN
        and item["config_entry_id"] == entry_id
        and item["entity_id"].startswith("conversation.")
    ]
    assert len(items) == 1, [item["entity_id"] for item in items]
    return items[0]


def _conversation_subentry_id(client: HaClient, entry_id: str) -> str:
    subentries = asyncio.run(client.ws_call(SUBENTRIES_LIST, entry_id=entry_id))
    ids = [s["subentry_id"] for s in subentries if s["subentry_type"] == "conversation"]
    assert len(ids) == 1, subentries
    return ids[0]


def _read_back(client: HaClient, entry_id: str, subentry_id: str) -> dict:
    """The subentry's values as the reconfigure form suggests them; the flow is deleted.

    Written here, not imported from the script, so the script is not its own oracle.
    """
    form = client.post(SUBENTRY_FLOW_PATH, {"handler": [entry_id, "conversation"], "subentry_id": subentry_id})
    flow_id = form.get("flow_id")
    try:
        assert form["type"] == "form", (form.get("type"), form.get("reason"))
        assert form["step_id"] == "init"
        fields = {field["name"]: field for field in form["data_schema"]}
        assert {"prompt", "llm_hass_api", "recommended"} <= set(fields), sorted(fields)
        return {
            name: field["description"]["suggested_value"]
            for name, field in fields.items()
            if "suggested_value" in (field.get("description") or {})
        }
    finally:
        if flow_id and form.get("type") == "form":
            client.delete(f"{SUBENTRY_FLOW_PATH}/{flow_id}")
            with pytest.raises(HaHttpError) as gone:
                client.get(f"{SUBENTRY_FLOW_PATH}/{flow_id}")
            assert gone.value.status == 404


@pytest.mark.stack
def test_conversation_agent_is_answer_only(ha):
    entry_id = _only_entry_id(ha)
    item = _conversation_registry_item(ha, entry_id)
    subentry_id = _conversation_subentry_id(ha, entry_id)
    assert item["config_subentry_id"] == subentry_id

    state = ha.get(f"{STATES_PATH}{item['entity_id']}")
    features = state["attributes"].get("supported_features")
    print(f"{item['entity_id']} state={state['state']!r} supported_features={features!r}")
    # The live entity's state, not the placeholder HA leaves while the entry is
    # unloaded, whose supported_features is the registry's copy.
    assert state["state"] != "unavailable"
    assert "restored" not in state["attributes"]
    # The pipeline reads this attribute (assist_pipeline/pipeline.py:1255-1259).
    assert isinstance(features, int)
    assert features & CONTROL == 0

    values = _read_back(ha, entry_id, subentry_id)
    prompt = values.get("prompt", "")
    print(
        f"read-back keys={sorted(values)} recommended={values.get('recommended')!r} "
        f"prompt length={len(prompt)} last sentence={prompt.rsplit('. ', 1)[-1]!r}"
    )
    assert "llm_hass_api" not in values
    assert values["recommended"] is False
    assert values["prompt"] == EXPECTED_PROMPT


def _read_back_advanced(client: HaClient, entry_id: str, subentry_id: str) -> dict:
    """The additional and model forms' suggested values, reached by submitting init and
    additional with what they suggest; the flow is deleted at the model form, so nothing is stored.

    Written here, not imported from the script, so the script is not its own oracle.
    """
    form = client.post(SUBENTRY_FLOW_PATH, {"handler": [entry_id, "conversation"], "subentry_id": subentry_id})
    flow_id = form.get("flow_id")
    values: dict[str, Any] = {}

    def suggested(step_form: dict) -> dict:
        return {
            f["name"]: f["description"]["suggested_value"]
            for f in step_form["data_schema"]
            if "suggested_value" in (f.get("description") or {})
        }

    try:
        assert form["type"] == "form" and form["step_id"] == "init", (form.get("type"), form.get("step_id"))
        init = suggested(form)
        form = client.post(f"{SUBENTRY_FLOW_PATH}/{flow_id}", {"prompt": init["prompt"], "recommended": False})
        assert form["type"] == "form" and form["step_id"] == "additional", (form.get("type"), form.get("step_id"))
        additional = suggested(form)
        values.update(additional)
        form = client.post(f"{SUBENTRY_FLOW_PATH}/{flow_id}", additional)
        assert form["type"] == "form" and form["step_id"] == "model", (form.get("type"), form.get("errors"))
        values.update(suggested(form))
        return values
    finally:
        if flow_id and form.get("type") == "form":
            client.delete(f"{SUBENTRY_FLOW_PATH}/{flow_id}")


@pytest.mark.stack
def test_conversation_agent_has_web_search(ha):
    entry_id = _only_entry_id(ha)
    subentry_id = _conversation_subentry_id(ha, entry_id)
    before = _snapshot(_anthropic_entries(ha))

    values = _read_back_advanced(ha, entry_id, subentry_id)
    print(f"read-back advanced values={values}")
    assert values == {**ADDITIONAL_SUBMIT, **MODEL_SUBMIT}
    # The walk stored nothing: no subentry update, so modified_at is unchanged.
    assert _snapshot(_anthropic_entries(ha)) == before


@pytest.mark.stack
def test_conversation_device_model_is_haiku_4_5(ha):
    entry_id = _only_entry_id(ha)
    item = _conversation_registry_item(ha, entry_id)
    devices = [d for d in asyncio.run(ha.ws_call(DEVICE_LIST)) if d["id"] == item["device_id"]]
    assert len(devices) == 1
    device = devices[0]
    print(f"device {device['id']} name={device['name']!r} model={device['model']!r} model_id={device['model_id']!r}")
    assert device["config_subentry_id"] == item["config_subentry_id"]
    assert re.fullmatch(r"claude-haiku-4-5(-\d{8})?", device["model_id"]), device["model_id"]


@pytest.mark.stack
def test_second_run_changes_nothing(ha):
    before = _snapshot(_anthropic_entries(ha))
    assert len(before) == 1
    entity = _conversation_registry_item(ha, before[0][0])["entity_id"]
    state_before = ha.get(f"{STATES_PATH}{entity}")

    code, out = _run_live()
    assert code == 0

    reported = json.loads(out)
    assert reported["created"] is False
    assert reported["updated"] is False
    assert reported["entry_id"] == before[0][0]
    # created_at and modified_at unchanged: no entry or subentry was added, replaced or updated.
    assert _snapshot(_anthropic_entries(ha)) == before
    # A reload removes and re-adds the entity, which writes a new state object.
    state_after = ha.get(f"{STATES_PATH}{entity}")
    print(f"{entity} last_updated before={state_before['last_updated']} after={state_after['last_updated']}")
    assert state_after["last_updated"] == state_before["last_updated"]
    assert state_after["attributes"] == state_before["attributes"]


@pytest.mark.stack
def test_agent_answers_briefly_for_speech(ha):
    """One Haiku call: a spoken-length answer, no newline, no list markers."""
    entity = _conversation_registry_item(ha, _only_entry_id(ha))["entity_id"]
    reply = ha.post(PROCESS_PATH, {"text": "What is the capital of France?", "language": "en", "agent_id": entity})
    speech = reply["response"]["speech"]["plain"]["speech"]
    print(f"response_type={reply['response'].get('response_type')!r} length={len(speech)} speech={speech!r}")
    assert "Paris" in speech
    assert len(speech) <= 300
    assert "\n" not in speech
    assert re.match(r"\s*([-*•]|\d+[.)])\s", speech) is None
    assert "**" not in speech


@pytest.mark.stack
def test_agent_answers_current_events_from_the_web(ha):
    """One Haiku call with web search: the question it declined before web search.

    The expected name holds for the presidential term from 2025-01-20 to
    2029-01-20; after that this assertion needs the then-current president.
    """
    entity = _conversation_registry_item(ha, _only_entry_id(ha))["entity_id"]
    question = "Who's the president of the United States?"
    reply = ha.post(PROCESS_PATH, {"text": question, "language": "en", "agent_id": entity})
    speech = reply["response"]["speech"]["plain"]["speech"]
    print(f"response_type={reply['response'].get('response_type')!r} speech={speech!r}")
    assert "Trump" in speech
    assert "\n" not in speech


@pytest.mark.stack
def test_live_bad_key_flow_rejected_and_deleted(ha):
    before = _snapshot(_anthropic_entries(ha))

    existing_ids = {row[0] for row in before}

    form = ha.post(FLOW_PATH, {"handler": DOMAIN})
    flow_id = form["flow_id"]
    result: dict = {}
    try:
        assert form["type"] == "form"
        assert form["step_id"] == "user"
        result = ha.post(f"{FLOW_PATH}/{flow_id}", {"api_key": INVALID_KEY})
        print(f"flow {flow_id} result type={result.get('type')!r} errors={result.get('errors')!r}")
        assert result["type"] == "form"
        assert result["errors"] == {"base": "authentication_error"}
    finally:
        created = (result.get("result") or {}).get("entry_id") if result.get("type") == "create_entry" else None
        if created is not None and created not in existing_ids:
            # The flow unexpectedly succeeded with the invalid key: remove only the
            # entry this test just created, never one that existed before it.
            print(f"removing entry {created} created by this test")
            ha.delete(f"{ENTRY_PATH}/{created}")
        elif created is None:
            try:
                ha.delete(f"{FLOW_PATH}/{flow_id}")
            except HaHttpError as err:
                # Reported, not raised, so it cannot hide the assertion above;
                # the 404 check below still requires the flow to be gone.
                print(f"cancelling flow {flow_id}: {err}")

    with pytest.raises(HaHttpError) as gone:
        ha.get(f"{FLOW_PATH}/{flow_id}")
    assert gone.value.status == 404
    assert _snapshot(_anthropic_entries(ha)) == before

