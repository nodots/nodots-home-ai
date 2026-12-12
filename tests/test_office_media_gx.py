"""``pi/office-media/gx.py``: the Guitarix voice-command helper (``~/bin/gx`` on the Pi).

The tests run it against a fake engine on a Unix socket that answers the
JSON-RPC calls the real engine answered on 2026-12-11 (``get``, ``presets``,
``getstate``) and records every call and notification it receives.
"""

import json
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

GX = Path(__file__).resolve().parent.parent / "pi" / "office-media" / "gx.py"
PRESETS = ["Setzer", "AC15", "Clean", "Act We Act"]


class FakeEngine:
    def __init__(self, path: Path, preset: str = "Setzer", state: str = "running"):
        self.path = path
        self.preset = preset
        self.state = state
        self.received: list[dict] = []
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(str(path))
        self.srv.listen()
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self) -> None:
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn: socket.socket) -> None:
        with conn, conn.makefile("rb") as reader:
            for line in reader:
                msg = json.loads(line)
                self.received.append(msg)
                result = self.answer(msg["method"], msg.get("params", []))
                if "id" in msg:
                    reply = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
                    conn.sendall((json.dumps(reply) + "\n").encode())

    def answer(self, method: str, params: list):
        if method == "get":
            values = {"system.current_bank": "My Presets", "system.current_preset": self.preset}
            return {k: values[k] for k in params}
        if method == "presets":
            return PRESETS if params == ["My Presets"] else []
        if method == "getstate":
            return self.state
        if method == "setpreset":
            self.preset = params[1]
        if method == "setstate":
            self.state = params[0]
        return None

    def calls(self, method: str) -> list[list]:
        return [m.get("params", []) for m in self.received if m["method"] == method]

    def close(self) -> None:
        self.srv.close()


@pytest.fixture
def engine():
    # AF_UNIX paths are limited to ~104 bytes on macOS; pytest's tmp_path is longer.
    with tempfile.TemporaryDirectory(dir="/tmp") as short:
        fake = FakeEngine(Path(short) / "engine.sock")
        yield fake
        fake.close()


def gx(engine: FakeEngine, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(GX), "--socket", str(engine.path), *args],
        capture_output=True, text=True, timeout=10, check=False,
    )


def test_preset_reports_current(engine):
    r = gx(engine, "preset")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "Setzer"


def test_preset_by_name_ignores_case_spaces_and_punctuation(engine):
    r = gx(engine, "preset", "ac", "15")
    assert r.returncode == 0, r.stderr
    assert engine.calls("setpreset") == [["My Presets", "AC15"]]
    assert r.stdout.strip() == "AC15"


def test_preset_by_name_multi_word(engine):
    r = gx(engine, "preset", "act", "we", "act.")
    assert r.returncode == 0, r.stderr
    assert engine.calls("setpreset") == [["My Presets", "Act We Act"]]


def test_unknown_preset_fails_and_lists_presets(engine):
    r = gx(engine, "preset", "metal")
    assert r.returncode == 1
    assert engine.calls("setpreset") == []
    assert "metal" in r.stderr
    assert "Setzer, AC15, Clean, Act We Act" in r.stderr


def test_next_preset_wraps(engine):
    engine.preset = "Act We Act"
    r = gx(engine, "next")
    assert r.returncode == 0, r.stderr
    assert engine.calls("setpreset") == [["My Presets", "Setzer"]]
    assert r.stdout.strip() == "Setzer"


def test_previous_preset_wraps(engine):
    r = gx(engine, "previous")
    assert r.returncode == 0, r.stderr
    assert engine.calls("setpreset") == [["My Presets", "Act We Act"]]


@pytest.mark.parametrize("word,state", [("mute", "stopped"), ("bypass", "bypassed"), ("play", "running")])
def test_state_commands(engine, word, state):
    r = gx(engine, word)
    assert r.returncode == 0, r.stderr
    assert engine.calls("setstate") == [[state]]
    assert r.stdout.strip() == state


def test_state_change_is_confirmed_by_getstate(engine):
    # The engine ignores the request: gx must report failure, not success.
    engine.answer_orig = engine.answer
    engine.answer = lambda m, p: None if m == "setstate" else (
        "running" if m == "getstate" else engine.answer_orig(m, p))
    r = gx(engine, "mute")
    assert r.returncode == 1
    assert "running" in r.stderr


@pytest.mark.parametrize("word,flag", [("on", 1), ("off", 0)])
def test_tuner(engine, word, flag):
    r = gx(engine, "tuner", word)
    assert r.returncode == 0, r.stderr
    assert engine.calls("switch_tuner") == [[flag]]


@pytest.mark.parametrize("args", [[], ["dance"], ["tuner"], ["tuner", "maybe"]])
def test_bad_usage_is_refused(engine, args):
    r = gx(engine, *args)
    assert r.returncode == 2
    assert engine.received == []


def test_engine_down_is_an_error(tmp_path):
    r = subprocess.run(
        [sys.executable, str(GX), "--socket", str(tmp_path / "missing.sock"), "preset"],
        capture_output=True, text=True, timeout=10, check=False,
    )
    assert r.returncode == 1
    assert "not running" in r.stderr
