"""Home Assistant's stored HTTP config trusts the local proxy (``scripts/ha_configure_http.py``).

The stub tests need no stack. They call the script's ``main`` in-process with
short waits, pointed with ``--url`` at an in-process stub that serves
WebSocket ``get_config``, ``http/config``, ``http/config/configure`` and
``http/config/promote``, and REST ``POST /api/config/core/check_config`` and
``GET /api/``, on one port, and records every call. The stub's configure and
promote follow ``components/http/websocket_api.py:83-167`` and
``components/http/config.py:367-409``. A restart begins after configure's
result has been sent and one more connection served; it drops the next few
WebSocket connections, then reports ``STARTING`` (refusing configure with
``not_running``) and comes up on the pending config (or on stable, if the
pending one is cleared or failed to apply).

The ``stack`` tests assert state only. They never send
``http/config/configure`` and never restart HA: the one live configure is a
worker step, not a test. The script run among them happens only after the
test has read the stored config and found it already at the target, so it
can only report ``updated: false``.

No test here holds the real token in a local variable: pytest prints a failing
frame's arguments and, with ``--showlocals``, its locals.
"""

import asyncio
import base64
import copy
import hashlib
import importlib.util
import json
import struct
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Self
from urllib.parse import urlsplit

import pytest
import requests
from helpers.env import load_env, require
from helpers.ha_client import HaClient

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
SCRIPT = REPO_ROOT / "scripts" / "ha_configure_http.py"
# The script's worst case on a host already at the target: the running wait
# (300 s) and one read. A run that would configure is never started here.
SCRIPT_TIMEOUT_SECONDS = 360

# Written here, not imported from the script, so the script is not its own oracle.
TRUSTED_PROXIES = ["127.0.0.1/32", "::1/128"]
FORWARDED_FOR = "203.0.113.7"
META_KEYS = ("created_at", "error", "error_message")
CHECK_CONFIG_PATH = "/api/config/core/check_config"
TOKEN_SLICE = 8

STUB_TOKEN = "stub-token-not-a-secret-0123456789abcdef"
# The NUC's stable config as read on 2026-09-26, before this package.
NUC_STABLE = {
    "server_port": 8123,
    "cors_allowed_origins": ["https://cast.home-assistant.io"],
    "login_attempts_threshold": -1,
    "ip_ban_enabled": True,
    "ssl_profile": "modern",
    "use_x_frame_options": True,
    "created_at": "2026-09-26T02:52:01.609352+00:00",
    "error": None,
    "error_message": None,
}
TARGET_STABLE = {**NUC_STABLE, "use_x_forwarded_for": True, "trusted_proxies": list(TRUSTED_PROXIES)}
# A restart drops this many WebSocket connections before HA answers again.
DOWN_CONNECTIONS = 2
# Then get_config reports STARTING this many times, and configure is refused meanwhile.
STARTING_READS = 2


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _strip_meta(config: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in config.items() if k not in META_KEYS}


def _leaks(text: str, token: str) -> bool:
    """True if any ``TOKEN_SLICE``-character slice of ``token`` occurs in ``text``."""
    return any(token[i : i + TOKEN_SLICE] in text for i in range(len(token) - TOKEN_SLICE + 1))


# --------------------------------------------------------------------------- stub


class StubHa:
    """The HTTP-config slice of Home Assistant 2026.9.3, on one port.

    ``states`` is the sequence ``get_config`` reports before ``RUNNING``.
    ``check`` is what ``check_config`` returns. ``configure_mode`` is one of:

    - ``normal``: as ``websocket_api.py:124-139`` (store, answer, restart);
    - ``no_restart_null``: answer ``restart: false`` and store nothing;
    - ``no_restart_pending``: store the config but answer ``restart: false``.

    ``restart_mode`` is ``normal`` or ``apply_failed`` (the pending config
    cannot be bound: ``config.py:572-592`` records ``apply_failed`` and runs on
    stable). ``forwarded`` is ``config`` (200 iff the running config trusts
    127.0.0.1, ``forwarded.py:99-115``) or ``reject`` (always 400).
    ``revert_after`` is the seconds from a restart to ``revert_at``.
    """

    def __init__(
        self,
        stable: dict[str, Any] | None = None,
        pending: dict[str, Any] | None = None,
        revert_at: str | None = None,
        states: list[str] | None = None,
        check: str = "valid",
        configure_mode: str = "normal",
        restart_mode: str = "normal",
        forwarded: str = "config",
        revert_after: float = 300.0,
    ):
        self.stable = copy.deepcopy(NUC_STABLE if stable is None else stable)
        self.pending = copy.deepcopy(pending)
        self.revert_at = revert_at
        self.active = "stable"
        self.states = list(states or [])
        self.check = check
        self.configure_mode = configure_mode
        self.restart_mode = restart_mode
        self.forwarded = forwarded
        self.revert_after = revert_after
        self.down = 0
        self.starting = 0
        self.restart_due = False
        self.pre_restart = 0
        self.restarts = 0
        # configure commands refused with not_running
        self.refused = 0
        self.ws_calls: list[tuple[str, dict[str, Any]]] = []
        self.requests: list[tuple[str, str, dict[str, str]]] = []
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
                if length:
                    self.rfile.read(length)
                with stub._lock:
                    stub.requests.append((method, self.path, dict(self.headers)))
                if self.headers.get("Authorization") != f"Bearer {STUB_TOKEN}":
                    self._json(401, {"message": "401: Unauthorized"})
                    return
                status, payload = stub.respond(method, self.path, self.headers)
                self._json(status, payload)

            def do_GET(self) -> None:
                if self.path == "/api/websocket":
                    with stub._lock:
                        stub.connection_opened()
                        dropped = stub.down > 0
                        if dropped:
                            stub.down -= 1
                    if dropped:
                        # HA is restarting: the connection closes with no response.
                        self.close_connection = True
                        return
                    stub.websocket(self)
                    return
                self._handle("GET")

            def do_POST(self) -> None:
                self._handle("POST")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    # -- REST

    def respond(self, method: str, path: str, headers: Any) -> tuple[int, Any]:
        with self._lock:
            if method == "POST" and path == CHECK_CONFIG_PATH:
                errors = None if self.check == "valid" else "stub: Invalid config for 'x'"
                return 200, {"result": self.check, "errors": errors, "warnings": None}
            if method == "GET" and path == "/api/":
                if headers.get("X-Forwarded-For") is None:
                    return 200, {"message": "API running."}
                running = self.pending if self.active == "pending" else self.stable
                trusted = running.get("use_x_forwarded_for") and "127.0.0.1/32" in running.get("trusted_proxies", [])
                if self.forwarded == "config" and trusted:
                    return 200, {"message": "API running."}
                return 400, {"message": "400: Bad Request"}
        return 404, {"message": f"stub: no route for {method} {path}"}

    # -- WebSocket commands

    def connection_opened(self) -> None:
        """Start a requested restart once the connection after the configure one has been served.

        Real HA sends configure's result first and restarts afterwards
        (``websocket_api.py:136-139``), so one more read still sees the old
        slot with the new pending config.
        """
        if not self.restart_due:
            return
        if self.pre_restart > 0:
            self.pre_restart -= 1
            return
        self.restart_due = False
        self._restart()

    def _restart(self) -> None:
        """Restart: drop the next connections, then report STARTING and refuse configure for a while."""
        self.restarts += 1
        self.down = DOWN_CONNECTIONS
        self.starting = STARTING_READS
        self.revert_at = None
        if self.pending is not None and self.pending["error"] is None:
            if self.restart_mode == "apply_failed":
                self.pending["error"] = "apply_failed"
                self.pending["error_message"] = "stub: cannot bind"
                self.active = "stable"
            else:
                self.active = "pending"
                self.revert_at = (datetime.now(UTC) + timedelta(seconds=self.revert_after)).isoformat()
        else:
            self.active = "stable"

    def command(self, message: dict[str, Any]) -> tuple[bool, Any]:
        kind = message["type"]
        with self._lock:
            self.ws_calls.append((kind, {k: v for k, v in message.items() if k not in ("id", "type")}))
            if kind == "get_config":
                if self.starting > 0:
                    self.starting -= 1
                    state = "STARTING"
                else:
                    state = self.states.pop(0) if self.states else "RUNNING"
                return True, {"state": state, "version": "2026.9.3"}
            if kind == "http/config":
                return True, {
                    "stable": copy.deepcopy(self.stable),
                    "pending": copy.deepcopy(self.pending),
                    "revert_at": self.revert_at,
                    "active_config_type": self.active,
                    "default": {},
                }
            if kind == "http/config/configure":
                if self.starting > 0:
                    # websocket_api.py:115-122
                    self.refused += 1
                    return False, {"code": "not_running", "message": "current state: STARTING"}
                return True, self._configure(message["config"])
            if kind == "http/config/promote":
                if self.pending is None or self.pending["error"] is not None:
                    return False, {"code": "not_allowed", "message": "No pending HTTP config to promote"}
                self.stable = self.pending
                self.pending = None
                if self.active == "pending":
                    self.active = "stable"
                self.revert_at = None
                return True, None
        return False, {"code": "unknown_command", "message": "Unknown command."}

    def _configure(self, config: dict[str, Any] | None) -> dict[str, bool]:
        previous = copy.deepcopy(self.pending)
        if self.configure_mode == "no_restart_null":
            return {"restart": False}
        # config.py:367-388
        if config is not None and _strip_meta(config) == _strip_meta(self.stable):
            config = None
        if (
            config is not None
            and self.pending is not None
            and self.pending["error"] is None
            and _strip_meta(config) == _strip_meta(self.pending)
        ):
            return {"restart": False}
        self.pending = None if config is None else {**config, "created_at": _now(), "error": None, "error_message": None}
        restart = self.pending != previous
        if self.configure_mode == "no_restart_pending":
            return {"restart": False}
        if restart:
            self.restart_due = True
            self.pre_restart = 1
        return {"restart": restart}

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
            success, result = self.command(message)
            reply: dict[str, Any] = {"id": message["id"], "type": "result", "success": success}
            reply["result" if success else "error"] = result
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

    def ws_types(self) -> list[str]:
        return [kind for kind, _ in self.ws_calls]

    def configure_payloads(self) -> list[Any]:
        return [payload["config"] for kind, payload in self.ws_calls if kind == "http/config/configure"]

    def rest(self, method: str, path: str) -> list[dict[str, str]]:
        return [headers for m, p, headers in self.requests if m == method and p == path]


def _load_script_module():
    spec = importlib.util.spec_from_file_location("ha_configure_http", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def script(tmp_path, monkeypatch):
    """The script module with short waits and a token-free data root."""
    module = _load_script_module()
    (tmp_path / ".env").write_text("HA_URL=http://127.0.0.1:1\nHA_TOKEN=\n")
    for name in ("HA_URL", "HA_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME_AI_DATA", str(tmp_path))
    monkeypatch.setattr(module, "RUNNING_WAIT_SECONDS", 3.0)
    monkeypatch.setattr(module, "RESTART_WAIT_SECONDS", 3.0)
    monkeypatch.setattr(module, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(module, "POLL_REQUEST_TIMEOUT", 2.0)
    return module


def _run(script, stub: StubHa, capsys) -> tuple[int, str, str]:
    code = script.main(["--url", stub.url, "--token", STUB_TOKEN])
    out, err = capsys.readouterr()
    print(f"main exit={code}")
    print(f"stdout: {out.strip()}")
    print(f"stderr: {err.strip()}")
    print(f"ws calls: {stub.ws_types()}")
    assert _leaks(out + err, STUB_TOKEN) is False
    return code, out, err


def _wanted(stable: dict[str, Any]) -> dict[str, Any]:
    return {**_strip_meta(stable), "use_x_forwarded_for": True, "trusted_proxies": TRUSTED_PROXIES}


# --------------------------------------------------------------------------- stub tests


def test_stub_happy_path_configures_verifies_and_promotes(script, capsys):
    with StubHa(states=["NOT_RUNNING", "STARTING"]) as stub:
        code, out, _err = _run(script, stub, capsys)

    assert code == 0
    assert json.loads(out) == {
        "updated": True,
        "restarted": True,
        "use_x_forwarded_for": True,
        "trusted_proxies": TRUSTED_PROXIES,
        "active_config_type": "stable",
    }
    assert stub.configure_payloads() == [_wanted(NUC_STABLE)]
    assert stub.restarts == 1
    assert stub.ws_types().count("http/config/promote") == 1
    # The script waited for RUNNING before reading anything.
    assert stub.ws_types()[:4] == ["get_config", "get_config", "get_config", "http/config"]
    assert len(stub.rest("POST", CHECK_CONFIG_PATH)) == 1
    forwarded = [h for h in stub.rest("GET", "/api/") if h.get("X-Forwarded-For") == FORWARDED_FOR]
    assert len(forwarded) == 1
    assert stub.pending is None
    assert stub.revert_at is None
    assert stub.stable["use_x_forwarded_for"] is True
    assert stub.stable["trusted_proxies"] == TRUSTED_PROXIES


def test_stub_already_configured_sends_no_configure(script, capsys):
    with StubHa(stable=TARGET_STABLE) as stub:
        code, out, _err = _run(script, stub, capsys)

    assert code == 0
    assert json.loads(out)["updated"] is False
    assert json.loads(out)["restarted"] is False
    assert "http/config/configure" not in stub.ws_types()
    assert "http/config/promote" not in stub.ws_types()
    assert stub.rest("POST", CHECK_CONFIG_PATH) == []
    assert stub.restarts == 0


def test_stub_failed_pending_is_reported_and_overwritten(script, capsys):
    failed = {**_wanted(NUC_STABLE), "created_at": "2026-09-25T10:00:00+00:00", "error": "not_promoted", "error_message": None}
    with StubHa(pending=failed) as stub:
        code, _out, err = _run(script, stub, capsys)

    assert code == 0
    assert "not_promoted" in err
    assert "2026-09-25T10:00:00+00:00" in err
    assert stub.configure_payloads() == [_wanted(NUC_STABLE)]
    assert stub.restarts == 1
    assert stub.pending is None
    assert stub.stable["created_at"] != "2026-09-25T10:00:00+00:00"
    assert stub.stable["trusted_proxies"] == TRUSTED_PROXIES


def test_stub_trial_in_progress_is_refused(script, capsys):
    trial = {**_wanted(NUC_STABLE), "created_at": "2026-09-26T09:00:00+00:00", "error": None, "error_message": None}
    with StubHa(pending=trial, revert_at="2026-09-26T09:05:30+00:00") as stub:
        code, out, err = _run(script, stub, capsys)

    assert code != 0
    assert out == ""
    assert "on trial" in err
    assert "2026-09-26T09:05:30+00:00" in err
    assert stub.configure_payloads() == []
    assert stub.rest("POST", CHECK_CONFIG_PATH) == []


def test_stub_unapplied_pending_is_refused_naming_it(script, capsys):
    stored = {**_wanted(NUC_STABLE), "created_at": "2026-09-26T08:00:00+00:00", "error": None, "error_message": None}
    with StubHa(pending=stored) as stub:
        code, out, err = _run(script, stub, capsys)

    assert code != 0
    assert out == ""
    assert "never applied" in err
    assert "created_at=2026-09-26T08:00:00+00:00" in err
    assert stub.configure_payloads() == []
    assert stub.rest("POST", CHECK_CONFIG_PATH) == []


@pytest.mark.parametrize(
    "proxies",
    [
        ["10.0.0.0/8"],
        ["127.0.0.1/32"],
        ["::1/128", "127.0.0.1/32"],
        ["127.0.0.1/32", "::1/128", "172.17.0.0/16"],
    ],
)
def test_stub_foreign_trusted_proxies_are_refused(script, capsys, proxies):
    with StubHa(stable={**NUC_STABLE, "use_x_forwarded_for": True, "trusted_proxies": proxies}) as stub:
        code, out, err = _run(script, stub, capsys)

    assert code != 0
    assert out == ""
    assert "never merged" in err
    assert stub.configure_payloads() == []
    assert stub.rest("POST", CHECK_CONFIG_PATH) == []


def test_stub_invalid_config_check_changes_nothing(script, capsys):
    with StubHa(check="invalid") as stub:
        code, out, err = _run(script, stub, capsys)

    assert code != 0
    assert out == ""
    assert "check_config" in err
    assert stub.configure_payloads() == []
    assert stub.restarts == 0


def test_stub_payload_keeps_every_other_stable_key(script, capsys):
    stable = {
        "server_host": ["0.0.0.0", "::"],
        "server_port": 8123,
        "cors_allowed_origins": ["https://cast.home-assistant.io", "https://example.invalid"],
        "use_x_forwarded_for": False,
        "login_attempts_threshold": 5,
        "ip_ban_enabled": False,
        "ssl_profile": "intermediate",
        "use_x_frame_options": False,
        "created_at": "2026-09-01T00:00:00+00:00",
        "error": None,
        "error_message": None,
    }
    with StubHa(stable=stable) as stub:
        code, _out, _err = _run(script, stub, capsys)

    assert code == 0
    [payload] = stub.configure_payloads()
    assert payload == {
        "server_host": ["0.0.0.0", "::"],
        "server_port": 8123,
        "cors_allowed_origins": ["https://cast.home-assistant.io", "https://example.invalid"],
        "use_x_forwarded_for": True,
        "trusted_proxies": ["127.0.0.1/32", "::1/128"],
        "login_attempts_threshold": 5,
        "ip_ban_enabled": False,
        "ssl_profile": "intermediate",
        "use_x_frame_options": False,
    }


def test_stub_restart_false_with_nothing_pending_is_not_updated(script, capsys):
    with StubHa(configure_mode="no_restart_null") as stub:
        code, out, _err = _run(script, stub, capsys)

    assert code == 0
    assert json.loads(out)["updated"] is False
    assert json.loads(out)["restarted"] is False
    assert stub.configure_payloads() == [_wanted(NUC_STABLE)]
    assert "http/config/promote" not in stub.ws_types()


def test_stub_restart_false_with_a_pending_config_rolls_back(script, capsys):
    with StubHa(configure_mode="no_restart_pending") as stub:
        stub_configure = stub._configure

        def configure_then_normal(config):
            # Only the first configure misbehaves; the rollback's is HA's own.
            result = stub_configure(config)
            stub.configure_mode = "normal"
            return result

        stub._configure = configure_then_normal
        code, out, err = _run(script, stub, capsys)

    assert code != 0
    assert out == ""
    assert "rolled back" in err
    assert stub.configure_payloads() == [_wanted(NUC_STABLE), None]
    assert "http/config/promote" not in stub.ws_types()
    assert stub.pending is None
    assert stub.active == "stable"


def test_stub_failed_verify_rolls_back_with_config_null(script, capsys):
    with StubHa(forwarded="reject") as stub:
        code, out, err = _run(script, stub, capsys)

    assert code != 0
    assert out == ""
    assert "returned 400" in err
    assert "rolled back" in err
    assert stub.configure_payloads() == [_wanted(NUC_STABLE), None]
    assert "http/config/promote" not in stub.ws_types()
    # Configure's restart, then the rollback's.
    assert stub.restarts == 2
    assert stub.pending is None
    assert stub.active == "stable"
    assert "trusted_proxies" not in stub.stable
    # The rollback saw its own restart begin and waited for HA to run again.
    assert stub.restart_due is False
    assert stub.starting == 0


def test_stub_pending_that_fails_to_apply_rolls_back(script, capsys):
    with StubHa(restart_mode="apply_failed") as stub:
        code, _out, err = _run(script, stub, capsys)

    assert code != 0
    assert "apply_failed" in err
    assert "rolled back" in err
    # The failure is seen while HA is still STARTING; the rollback's configure
    # waits for RUNNING instead of being refused with not_running.
    assert stub.refused == 0
    assert stub.configure_payloads() == [_wanted(NUC_STABLE), None]
    assert "http/config/promote" not in stub.ws_types()
    assert stub.pending is None
    assert stub.active == "stable"
    assert stub.restarts == 2
    assert stub.starting == 0


def test_stub_revert_too_close_rolls_back_before_verifying(script, capsys):
    # revert_at 30 s after the restart leaves less than the 60 s margin.
    with StubHa(revert_after=30.0) as stub:
        code, _out, err = _run(script, stub, capsys)

    assert code != 0
    assert "revert_at" in err
    assert stub.configure_payloads() == [_wanted(NUC_STABLE), None]
    assert [h for h in stub.rest("GET", "/api/") if h.get("X-Forwarded-For")] == []
    assert "http/config/promote" not in stub.ws_types()
    assert stub.pending is None


def test_stub_not_running_fails_after_bounded_wait(script, capsys):
    started = time.monotonic()
    with StubHa(states=["STARTING"] * 10_000) as stub:
        code, _out, err = _run(script, stub, capsys)
    elapsed = time.monotonic() - started

    assert code != 0
    assert "STARTING" in err
    assert 3.0 <= elapsed < 15, elapsed
    assert set(stub.ws_types()) == {"get_config"}


def test_script_help_names_url_and_token():
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"], check=False, capture_output=True, text=True, timeout=30, cwd=REPO_ROOT
    )
    assert proc.returncode == 0
    assert "--url" in proc.stdout
    assert "--token" in proc.stdout


def test_leaks_detects_a_slice():
    """Control for the leak assertion: an embedded slice is found, a near miss is not."""
    assert _leaks(f"error: {STUB_TOKEN[10:20]} rejected", STUB_TOKEN) is True
    assert _leaks(f"error: {STUB_TOKEN[10:17]} rejected", STUB_TOKEN) is False


# --------------------------------------------------------------------------- stack


@pytest.fixture(scope="module")
def ha() -> HaClient:
    # ``Env``'s repr names keys only; the client's repr redacts the token.
    return HaClient.from_env(load_env())


def _forwarded_status(host: str) -> int:
    """Status of ``GET http://<host>:<HA port>/api/`` with ``X-Forwarded-For``; the token stays here."""
    env = load_env()
    port = urlsplit(require(env, "HA_URL")).port or 8123
    try:
        response = requests.get(
            f"http://{host}:{port}/api/",
            headers={"Authorization": f"Bearer {require(env, 'HA_TOKEN')}", "X-Forwarded-For": FORWARDED_FOR},
            timeout=30,
        )
    except requests.RequestException as err:
        # The chain is dropped: urllib3's frames hold the headers as arguments.
        raise RuntimeError(f"GET http://{host}:{port}/api/: {type(err).__name__}") from None
    return response.status_code


def _real_token_leaked(text: str) -> bool:
    return _leaks(text, require(load_env(), "HA_TOKEN"))


def _http_config(client: HaClient) -> dict[str, Any]:
    current = asyncio.run(client.ws_call("http/config"))
    stable = current["stable"]
    print(
        f"active_config_type={current['active_config_type']!r} revert_at={current['revert_at']!r} "
        f"pending={'null' if current['pending'] is None else 'set'} "
        f"use_x_forwarded_for={stable.get('use_x_forwarded_for')!r} trusted_proxies={stable.get('trusted_proxies')!r}"
    )
    return current


def _at_target(current: dict[str, Any]) -> bool:
    stable = current["stable"]
    return (
        stable.get("use_x_forwarded_for") is True
        and stable.get("trusted_proxies") == TRUSTED_PROXIES
        and current["pending"] is None
        and current["revert_at"] is None
        and current["active_config_type"] == "stable"
    )


@pytest.mark.stack
@pytest.mark.parametrize("host", ["127.0.0.1", "[::1]"])
def test_forwarded_header_request_from_loopback_is_accepted(host):
    status = _forwarded_status(host)
    print(f"GET http://{host}:<port>/api/ with X-Forwarded-For: {FORWARDED_FOR} -> {status}")
    assert status == 200


@pytest.mark.stack
def test_stored_http_config_trusts_exactly_the_local_proxies(ha):
    current = _http_config(ha)
    assert current["stable"].get("use_x_forwarded_for") is True
    assert current["stable"].get("trusted_proxies") == TRUSTED_PROXIES
    assert current["pending"] is None
    assert current["revert_at"] is None
    assert current["active_config_type"] == "stable"


@pytest.mark.stack
def test_script_run_reports_not_updated(ha):
    # Never start a run that would configure: that restarts HA inside make test.
    current = _http_config(ha)
    assert _at_target(current), "stored HTTP config is not at the target; the script is not run from a test"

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
    leaked = _real_token_leaked(proc.stdout + proc.stderr)
    code = proc.returncode
    out = "" if leaked else proc.stdout
    err = "" if leaked else proc.stderr
    del proc
    if leaked:
        pytest.fail("script output withheld: it contains a slice of HA_TOKEN")
    print(f"script exit={code}")
    print(f"script stdout: {out.strip()}")
    print(f"script stderr: {err.strip()}")

    assert code == 0
    reported = json.loads(out)
    assert reported == {
        "updated": False,
        "restarted": False,
        "use_x_forwarded_for": True,
        "trusted_proxies": TRUSTED_PROXIES,
        "active_config_type": "stable",
    }
    assert _at_target(_http_config(ha))
