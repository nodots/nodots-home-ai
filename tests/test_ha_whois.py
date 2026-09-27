"""The who-is sentence-trigger automation, created by ``scripts/ha_add_whois_trigger.py``.

The stub tests need no stack. They point ``--url`` at an in-process stub that
serves, on one port, the ``anthropic`` config-entry listing, the automation
config endpoint ``/api/config/automation/config/<id>``, ``/api/states``, and a
minimal WebSocket with ``config/entity_registry/list`` and
``automation/config``. The stub follows HA 2026.9.3: a ``POST`` stores
``{"id": <id>, **body}`` whole (``components/config/automation.py:59-99``) and
the reload it schedules is not awaited (``components/config/view.py:132-139``),
so the loaded config lags the stored one for a few reads. Its Claude
conversation entity is deliberately not ``conversation.claude_conversation``,
so a script that assumed that id would fail.

The ``stack`` test reads the automation back from the running HA and changes
nothing: it neither runs the script nor writes the automation.

The expected payload is written here, not imported from the script, so the
script is not its own oracle.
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
from helpers.env import load_env
from helpers.ha_client import HaClient

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
SCRIPT = REPO_ROOT / "scripts" / "ha_add_whois_trigger.py"
SCRIPT_TIMEOUT_SECONDS = 180

AUTOMATION_ID = "home_ai_whois_to_claude"
CONFIG_PATH = f"/api/config/automation/config/{AUTOMATION_ID}"
ENTRY_PATH = "/api/config/config_entries/entry?domain=anthropic"
STATES_PATH = "/api/states"
REGISTRY_LIST = "config/entity_registry/list"
AUTOMATION_CONFIG_WS = "automation/config"
TOKEN_SLICE = 8

STUB_TOKEN = "stub-token-Q7vWm2Rt9Lp4Xz8Nc1Bh6Jd3Fs5Gk0Yu-not-a-secret"
ENTRY_ID = "01STUBANTHROPICENTRY000000"
# Not HA's default entity id: the script must resolve it, not assume it.
AGENT = "conversation.claude_conversation_2"
AUTOMATION_ENTITY = "automation.who_is_questions_to_claude"


LOCAL_REPLY = "I can only answer that on the Claude pipeline."


def expected_payload(agent: str) -> dict[str, Any]:
    """The automation exactly as issue #74's amendment specifies it: Claude only for the Claude agent."""
    return {
        "alias": "Who-is questions to Claude",
        "mode": "parallel",
        "triggers": [{"trigger": "conversation", "command": ["who is {question}", "who's {question}"]}],
        "actions": [
            {
                "choose": [
                    {
                        "conditions": [
                            {
                                "condition": "template",
                                "value_template": "{{ trigger.user_input.agent_id == '" + agent + "' }}",
                            }
                        ],
                        "sequence": [
                            {
                                "action": "conversation.process",
                                "data": {"agent_id": agent, "text": "{{ trigger.sentence }}"},
                                "response_variable": "answer",
                            },
                            {"set_conversation_response": "{{ answer.response.speech.plain.speech }}"},
                        ],
                    }
                ],
                "default": [{"set_conversation_response": LOCAL_REPLY}],
            }
        ],
    }


def pre_amendment_payload(agent: str) -> dict[str, Any]:
    """The payload before the amendment, as installed on existing hosts: Claude on every pipeline."""
    return {
        "alias": "Who-is questions to Claude",
        "mode": "parallel",
        "triggers": [{"trigger": "conversation", "command": ["who is {question}", "who's {question}"]}],
        "actions": [
            {
                "action": "conversation.process",
                "data": {"agent_id": agent, "text": "{{ trigger.sentence }}"},
                "response_variable": "answer",
            },
            {"set_conversation_response": "{{ answer.response.speech.plain.speech }}"},
        ],
    }


def expected_stored(agent: str) -> dict[str, Any]:
    return {"id": AUTOMATION_ID, **expected_payload(agent)}


def _leaks(text: str, secret: str) -> bool:
    return any(secret[i : i + TOKEN_SLICE] in text for i in range(len(secret) - TOKEN_SLICE + 1))


def _entry(state: str = "loaded", entry_id: str = ENTRY_ID) -> dict[str, Any]:
    return {"entry_id": entry_id, "domain": "anthropic", "title": "Claude", "state": state}


REGISTRY = [
    {"entity_id": AGENT, "platform": "anthropic", "config_entry_id": ENTRY_ID},
    {"entity_id": "ai_task.claude_ai_task", "platform": "anthropic", "config_entry_id": ENTRY_ID},
    # Same platform, another entry: only the entry-id filter excludes it.
    {"entity_id": "conversation.claude_elsewhere", "platform": "anthropic", "config_entry_id": "01OTHERANTHROPIC"},
    # Same entry id, another platform: only the platform filter excludes it.
    {"entity_id": "conversation.impostor", "platform": "ollama", "config_entry_id": ENTRY_ID},
    {"entity_id": "conversation.home_assistant", "platform": "conversation", "config_entry_id": None},
]


class StubHa:
    """Anthropic entries, the automation config API, states and a WebSocket, on one port.

    ``stored`` is the automation's stored config (``None``: absent). The loaded
    config starts equal to it; after a ``POST`` it keeps the old value for
    ``lag`` ``automation/config`` reads, and never changes if ``never_loads``.
    """

    def __init__(
        self,
        stored: dict[str, Any] | None = None,
        entries: list[dict[str, Any]] | None = None,
        registry: list[dict[str, Any]] | None = None,
        lag: int = 2,
        never_loads: bool = False,
    ):
        self.stored = stored
        self.loaded = stored
        self.entries = [_entry()] if entries is None else entries
        self.registry = list(REGISTRY) if registry is None else registry
        self.lag = lag
        self.never_loads = never_loads
        self._lag_left = 0
        self._pending: dict[str, Any] | None = None
        self.requests: list[tuple[str, str, Any]] = []
        self.ws_types: list[str] = []
        self.loaded_reads = 0
        self._ws_gap = 0
        self.not_found_served = 0
        self._lock = threading.Lock()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def _json(self, status: int, payload: Any) -> None:
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                body = json.loads(raw) if raw else None
                with stub._lock:
                    stub.requests.append((method, self.path, body))
                if self.headers.get("Authorization") != f"Bearer {STUB_TOKEN}":
                    self._json(401, {"message": "401: Unauthorized"})
                    return
                status, payload = stub.respond(method, self.path, body)
                self._json(status, payload)

            def do_GET(self) -> None:
                if self.path == "/api/websocket":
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
            if method == "GET" and path == ENTRY_PATH:
                return 200, [dict(entry) for entry in self.entries]
            if method == "GET" and path == CONFIG_PATH:
                if self.stored is None:
                    return 404, {"message": "Resource not found"}
                return 200, self.stored
            if method == "POST" and path == CONFIG_PATH:
                # components/config/automation.py:59-99: the whole item is replaced.
                self.stored = {"id": AUTOMATION_ID, **body}
                if self.loaded is not None:
                    # automation/__init__.py:1218-1221: a changed automation is removed,
                    # then re-added; a state listed just before the removal names an
                    # entity that automation/config no longer finds.
                    self._ws_gap = 1
                if not self.never_loads:
                    self._pending = self.stored
                    self._lag_left = self.lag
                return 200, {"result": "ok"}
            if method == "GET" and path == STATES_PATH:
                self._tick()
                states = [
                    {"entity_id": "automation.something_else", "state": "on", "attributes": {"id": "other"}},
                    {"entity_id": "sun.sun", "state": "above_horizon", "attributes": {}},
                ]
                if self.loaded is not None:
                    states.append(
                        {
                            "entity_id": AUTOMATION_ENTITY,
                            "state": "on",
                            "attributes": {"id": AUTOMATION_ID, "friendly_name": "Who-is questions to Claude"},
                        }
                    )
                return 200, states
        return 404, {"message": f"stub: no route for {method} {path}"}

    def _tick(self) -> None:
        """One read of loaded state; the scheduled reload applies after ``lag`` of them. Caller holds the lock."""
        self.loaded_reads += 1
        if self._pending is not None:
            if self._lag_left > 0:
                self._lag_left -= 1
            else:
                self.loaded = self._pending
                self._pending = None

    def _automation_config(self, entity_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._tick()
            if self._ws_gap > 0:
                self._ws_gap -= 1
                self.not_found_served += 1
                return None
            if entity_id != AUTOMATION_ENTITY or self.loaded is None:
                return None
            return {"config": self.loaded}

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
        _, data = recv()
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
            if message["type"] == REGISTRY_LIST:
                reply = {"id": message["id"], "type": "result", "success": True, "result": self.registry}
            elif message["type"] == AUTOMATION_CONFIG_WS:
                result = self._automation_config(message.get("entity_id"))
                if result is None:
                    reply = {
                        "id": message["id"],
                        "type": "result",
                        "success": False,
                        "error": {"code": "not_found", "message": "Entity not found"},
                    }
                else:
                    reply = {"id": message["id"], "type": "result", "success": True, "result": result}
            else:
                reply = {"id": message["id"], "type": "result", "success": True, "result": None}
            send(0x1, json.dumps(reply).encode())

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

    def posts(self) -> list[tuple[str, Any]]:
        return [(p, body) for m, p, body in self.requests if m == "POST"]

    def writes(self) -> list[tuple[str, str]]:
        """Every request that is not a read."""
        return [(m, p) for m, p, _ in self.requests if m != "GET"]


class ProcessEnv(dict):
    """A copy of ``os.environ`` whose ``repr`` names only the keys."""

    def __repr__(self) -> str:
        return f"ProcessEnv(keys={sorted(self)!r})"


@pytest.fixture
def data_dir(tmp_path) -> Path:
    """A data root with a token-free ``.env`` and an unreadable ``automations.yaml``.

    The script must never open ``automations.yaml``; it would fail if it tried.
    """
    (tmp_path / ".env").write_text("HA_URL=http://127.0.0.1:1\nHA_TOKEN=\n")
    automations = tmp_path / "homeassistant" / "automations.yaml"
    automations.parent.mkdir(parents=True)
    automations.write_text("[]\n")
    automations.chmod(0)
    yield tmp_path
    automations.chmod(stat.S_IRUSR | stat.S_IWUSR)


@pytest.fixture
def stub_env(data_dir) -> ProcessEnv:
    env = ProcessEnv({k: v for k, v in os.environ.items() if k not in ("HA_URL", "HA_TOKEN", "ANTHROPIC_API_KEY")})
    env["HOME_AI_DATA"] = str(data_dir)
    return env


def _run_script(stub: StubHa, env: ProcessEnv, *extra: str) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--url", stub.url, "--token", STUB_TOKEN, *extra],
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
    print(f"stub requests: {[(m, p) for m, p, _ in stub.requests]}; ws: {stub.ws_types}")
    return proc


def _assert_automations_file_untouched(data_dir: Path) -> None:
    automations = data_dir / "homeassistant" / "automations.yaml"
    assert stat.S_IMODE(automations.stat().st_mode) == 0
    assert sorted(p.name for p in (data_dir / "homeassistant").iterdir()) == ["automations.yaml"]


def test_stub_create_posts_the_exact_payload(stub_env, data_dir):
    with StubHa(stored=None) as stub:
        proc = _run_script(stub, stub_env)

    assert _leaks(proc.stdout + proc.stderr, STUB_TOKEN) is False
    assert proc.returncode == 0
    # Exactly one write: the automation, at its fixed id, with the payload as specified
    # and the agent id the stub's registry resolves to.
    assert stub.writes() == [("POST", CONFIG_PATH)]
    assert stub.posts() == [(CONFIG_PATH, expected_payload(AGENT))]
    assert stub.stored == expected_stored(AGENT)
    # The script waited for the reload to apply the new config.
    assert stub.loaded_reads > stub.lag
    assert AUTOMATION_CONFIG_WS in stub.ws_types
    assert json.loads(proc.stdout) == {
        "automation_id": AUTOMATION_ID,
        "entity_id": AUTOMATION_ENTITY,
        "agent_id": AGENT,
        "created": True,
        "updated": False,
    }
    _assert_automations_file_untouched(data_dir)


def test_stub_unchanged_sends_nothing(stub_env, data_dir):
    with StubHa(stored=expected_stored(AGENT)) as stub:
        proc = _run_script(stub, stub_env)

    assert _leaks(proc.stdout + proc.stderr, STUB_TOKEN) is False
    assert proc.returncode == 0
    assert stub.writes() == []
    assert json.loads(proc.stdout) == {
        "automation_id": AUTOMATION_ID,
        "entity_id": AUTOMATION_ENTITY,
        "agent_id": AGENT,
        "created": False,
        "updated": False,
    }
    _assert_automations_file_untouched(data_dir)


def _drifted(change: str) -> dict[str, Any]:
    stored = expected_stored(AGENT)
    branch = stored["actions"][0]["choose"][0]
    if change == "pre-amendment payload":
        stored = {"id": AUTOMATION_ID, **pre_amendment_payload(AGENT)}
    elif change == "stale agent in the call":
        branch["sequence"][0]["data"]["agent_id"] = "conversation.claude_conversation"
    elif change == "stale agent in the condition":
        branch["conditions"][0]["value_template"] = "{{ trigger.user_input.agent_id == 'conversation.claude_conversation' }}"
    elif change == "default forwards":
        stored["actions"][0]["default"] = branch["sequence"]
    elif change == "extra key":
        stored["description"] = "edited in the UI"
    elif change == "sentence removed":
        stored["triggers"][0]["command"] = ["who is {question}"]
    elif change == "mode":
        stored["mode"] = "single"
    elif change == "response template":
        branch["sequence"][1] = {"set_conversation_response": "{{ answer }}"}
    return stored


@pytest.mark.parametrize(
    "change",
    [
        "pre-amendment payload",
        "stale agent in the call",
        "stale agent in the condition",
        "default forwards",
        "extra key",
        "sentence removed",
        "mode",
        "response template",
    ],
)
def test_stub_drift_is_rewritten_whole(stub_env, data_dir, change):
    with StubHa(stored=_drifted(change)) as stub:
        proc = _run_script(stub, stub_env)

    assert _leaks(proc.stdout + proc.stderr, STUB_TOKEN) is False
    assert proc.returncode == 0
    assert stub.writes() == [("POST", CONFIG_PATH)]
    assert stub.posts() == [(CONFIG_PATH, expected_payload(AGENT))]
    assert stub.stored == expected_stored(AGENT)
    # The reload's remove-then-add window was hit and waited through.
    assert stub.not_found_served == 1
    reported = json.loads(proc.stdout)
    assert (reported["created"], reported["updated"]) == (False, True)
    _assert_automations_file_untouched(data_dir)


MISSING_AGENT = {
    "no entry": ({"entries": []}, "no anthropic config entry"),
    "entry not loaded": ({"entries": [_entry("setup_retry")]}, "'setup_retry'"),
    "no conversation entity": (
        {"registry": [item for item in REGISTRY if item["entity_id"] != AGENT]},
        "0 conversation entities",
    ),
    "two conversation entities": (
        {"registry": [*REGISTRY, {"entity_id": "conversation.claude_b", "platform": "anthropic", "config_entry_id": ENTRY_ID}]},
        "2 conversation entities",
    ),
    "two entries": ({"entries": [_entry(), _entry(entry_id="01SECONDANTHROPIC")]}, "2 anthropic entries"),
}


@pytest.mark.parametrize("case", sorted(MISSING_AGENT))
def test_stub_missing_agent_is_refused_before_any_write(stub_env, data_dir, case):
    kwargs, message = MISSING_AGENT[case]
    with StubHa(stored=None, **kwargs) as stub:
        proc = _run_script(stub, stub_env)

    assert _leaks(proc.stdout + proc.stderr, STUB_TOKEN) is False
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert message in proc.stderr
    assert stub.writes() == []
    # Refused before the automation was even read.
    assert [p for _, p, _ in stub.requests if p == CONFIG_PATH] == []
    _assert_automations_file_untouched(data_dir)


def test_stub_bad_token_fails_without_echoing_it(stub_env):
    wrong = "wrong-token-Zx81Qp0Lm2Nb7Vc4Kd6Hs9Ty3Wr5-also-fake"
    with StubHa(stored=None) as stub:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--url", stub.url, "--token", wrong],
            check=False,
            capture_output=True,
            text=True,
            timeout=SCRIPT_TIMEOUT_SECONDS,
            cwd=REPO_ROOT,
            env=stub_env,
        )
    print(f"script exit={proc.returncode} stderr={proc.stderr.strip()}")

    assert _leaks(proc.stdout + proc.stderr, wrong) is False
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "HaAuthError" in proc.stderr
    assert stub.writes() == []


def _load_script_module():
    spec = importlib.util.spec_from_file_location("ha_add_whois_trigger", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stub_reload_that_never_applies_fails_after_bounded_wait(data_dir, monkeypatch, capsys):
    script = _load_script_module()
    for name in ("HA_URL", "HA_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME_AI_DATA", str(data_dir))
    monkeypatch.setattr(script, "WAIT_SECONDS", 2.0)
    monkeypatch.setattr(script, "POLL_SECONDS", 0.2)

    started = time.monotonic()
    with StubHa(stored=_drifted("stale agent in the call"), never_loads=True) as stub:
        code = script.main(["--url", stub.url, "--token", STUB_TOKEN])
    elapsed = time.monotonic() - started
    out, err = capsys.readouterr()
    print(f"main exit={code} elapsed={elapsed:.1f}s stderr={err.strip()}")

    assert _leaks(out + err, STUB_TOKEN) is False
    assert code != 0
    assert out == ""
    assert "not loaded as written" in err
    assert 2.0 <= elapsed < 15, elapsed
    assert stub.writes() == [("POST", CONFIG_PATH)]


def test_script_help_names_url_and_token():
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"], check=False, capture_output=True, text=True, timeout=60, cwd=REPO_ROOT
    )
    assert proc.returncode == 0
    assert "--url" in proc.stdout
    assert "--token" in proc.stdout


def test_leaks_detects_a_slice():
    assert _leaks("x" + STUB_TOKEN[5 : 5 + TOKEN_SLICE] + "y", STUB_TOKEN) is True
    assert _leaks("nothing here", STUB_TOKEN) is False


# --------------------------------------------------------------------------- stack


@pytest.fixture(scope="module")
def ha() -> HaClient:
    # ``Env``'s repr names keys only; the client's repr redacts the token.
    return HaClient.from_env(load_env())


def _claude_agent(client: HaClient) -> str:
    """The Claude conversation entity, resolved here independently of the scripts."""
    entries = [e for e in client.get(ENTRY_PATH) if e["domain"] == "anthropic"]
    assert [e["state"] for e in entries] == ["loaded"], [(e["entry_id"], e["state"]) for e in entries]
    registry = asyncio.run(client.ws_call(REGISTRY_LIST))
    agents = sorted(
        item["entity_id"]
        for item in registry
        if item.get("platform") == "anthropic"
        and item.get("config_entry_id") == entries[0]["entry_id"]
        and item["entity_id"].startswith("conversation.")
    )
    assert len(agents) == 1, agents
    return agents[0]


@pytest.mark.stack
def test_whois_automation_exists_and_matches(ha):
    agent = _claude_agent(ha)
    stored = ha.get(CONFIG_PATH)
    print(f"stored automation {AUTOMATION_ID}: {json.dumps(stored)}")
    assert stored == expected_stored(agent)

    entities = [
        state
        for state in ha.get(STATES_PATH)
        if state["entity_id"].startswith("automation.") and state["attributes"].get("id") == AUTOMATION_ID
    ]
    assert len(entities) == 1, [state["entity_id"] for state in entities]
    entity = entities[0]
    print(f"{entity['entity_id']} state={entity['state']!r} mode={entity['attributes'].get('mode')!r}")
    assert entity["state"] == "on"
    loaded = asyncio.run(ha.ws_call(AUTOMATION_CONFIG_WS, entity_id=entity["entity_id"]))["config"]
    assert loaded == expected_stored(agent)
