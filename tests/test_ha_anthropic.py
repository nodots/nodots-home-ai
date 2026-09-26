"""The ``anthropic`` config entry, created by ``scripts/ha_add_anthropic.py``.

The stub tests need no stack. They point ``--url`` at an in-process stub that
serves the config-entry REST endpoints and a minimal WebSocket
``config/entity_registry/list`` on one port, and records every request. Their
keys are fakes; each asserts that no 8-character slice of the key reaches the
script's stdout or stderr.

The ``stack`` tests run against the singleton HA on the execution host, whose
``.env`` holds the real ``ANTHROPIC_API_KEY``. They run in file order: the first
runs the script (creating the entry the first time it ever runs on a host, and
reporting it thereafter), the second runs it again and requires that nothing
changed, the third starts its own flow with a known-bad key and deletes that
flow. None of them deletes or edits the ``anthropic`` entry.

No test here holds the real key in a local variable or takes the ``env``
fixture directly: pytest prints a failing frame's arguments and, with
``--showlocals``, its locals. ``_real_key_leaked`` loads the key inside its own
frame and returns only a boolean.

Verified against home-assistant/core tag 2026.9.3: see the script's docstring.
"""

import asyncio
import base64
import hashlib
import importlib.util
import json
import os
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
# The script's worst case: flow start and submit (30 s each) plus its 60 s wait
# and one poll's 10 s client timeout.
SCRIPT_TIMEOUT_SECONDS = 180
DOMAIN = "anthropic"
ENTRY_PATH = "/api/config/config_entries/entry"
FLOW_PATH = "/api/config/config_entries/flow"
REGISTRY_LIST = "config/entity_registry/list"
KEY_SLICE = 8

STUB_TOKEN = "stub-token-not-a-secret"
FAKE_KEY = "sk-ant-api03-FAKEkeyQ7vWm2Rt9Lp4Xz8Nc1Bh6Jd3Fs5Gk0Yu-fakeTAIL"
INVALID_KEY = "sk-ant-invalid"
ENTRY_ID = "01STUBANTHROPICENTRY000000"
FLOW_ID = "stubflow0123456789"
CONVERSATION_ENTITY = "conversation.claude_conversation"


def _leaks(text: str, key: str) -> bool:
    """True if any ``KEY_SLICE``-character slice of ``key`` occurs in ``text``."""
    return any(key[i : i + KEY_SLICE] in text for i in range(len(key) - KEY_SLICE + 1))


def _real_key_leaked(text: str) -> bool:
    """Whether a slice of the host's real key is in ``text``. The key never leaves this frame."""
    return _leaks(text, require(load_env(), "ANTHROPIC_API_KEY"))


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
    {"entity_id": CONVERSATION_ENTITY, "platform": DOMAIN, "config_entry_id": ENTRY_ID},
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
    """

    def __init__(self, mode: str):
        self.mode = mode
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
        return 404, {"message": f"stub: no route for {method} {path}"}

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

    reported = json.loads(proc.stdout)
    assert reported == {
        "entry_id": ENTRY_ID,
        "title": "Claude",
        "created": True,
        "state": "loaded",
        "conversation_entity": CONVERSATION_ENTITY,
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


def test_stub_existing_entry_starts_no_flow(stub_env):
    with StubHa("existing") as stub:
        proc = _run_script("--url", stub.url, "--token", STUB_TOKEN, env=stub_env)
    print(f"stub requests: {[(m, p) for m, p, _ in stub.requests]}")

    assert _leaks(proc.stdout + proc.stderr, FAKE_KEY) is False
    assert proc.returncode == 0
    assert [p for m, p, _ in stub.requests if p.startswith(FLOW_PATH)] == []
    assert [m for m, _, _ in stub.requests if m != "GET"] == []

    reported = json.loads(proc.stdout)
    assert reported == {
        "entry_id": ENTRY_ID,
        "title": "Claude",
        "created": False,
        "state": "loaded",
        "conversation_entity": CONVERSATION_ENTITY,
    }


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
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        check=False,
        capture_output=True,
        text=True,
        timeout=SCRIPT_TIMEOUT_SECONDS,
        cwd=REPO_ROOT,
    )
    leaked = _real_key_leaked(proc.stdout + proc.stderr)
    code = proc.returncode
    out = "" if leaked else proc.stdout
    err = "" if leaked else proc.stderr
    del proc
    if leaked:
        pytest.fail("script output withheld: it contains a slice of ANTHROPIC_API_KEY")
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
    assert _conversation_entities(ha, entries[0]["entry_id"]) == [reported["conversation_entity"]]
    state = ha.get(f"/api/states/{reported['conversation_entity']}")
    assert state["state"] != "unavailable"
    assert {e["entry_id"] for e in ha.get(ENTRY_PATH) if e["domain"] != DOMAIN} == others_before


@pytest.mark.stack
def test_second_run_changes_nothing(ha):
    before = _snapshot(_anthropic_entries(ha))
    assert len(before) == 1

    code, out = _run_live()
    assert code == 0

    reported = json.loads(out)
    assert reported["created"] is False
    assert reported["entry_id"] == before[0][0]
    # created_at and modified_at unchanged: no entry was added, replaced or updated.
    assert _snapshot(_anthropic_entries(ha)) == before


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

