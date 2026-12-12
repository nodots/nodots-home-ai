#!/usr/bin/env python3
"""Voice commands for the Guitarix engine, over its JSON-RPC Unix socket.

Installed on the office-media Pi as ~/bin/gx; guitar-remote calls it for Home
Assistant's conversation triggers.

Usage:
  gx [--socket PATH] preset              print the current preset
  gx [--socket PATH] preset NAME...      switch to NAME in the current bank
  gx [--socket PATH] next | previous     next or previous preset, wrapping
  gx [--socket PATH] play | mute | bypass
  gx [--socket PATH] tuner on | off

Preset names match ignoring case, spaces and punctuation ("ac 15" is AC15).
A name that matches no preset is an error, never a nearby preset. Every change
is read back from the engine before success is reported.

Exit status: 0 done, 1 engine refused or unreachable, 2 bad usage.
"""

import json
import os
import re
import socket
import sys

DEFAULT_SOCKET = f"/run/user/{os.getuid()}/guitarix-engine.sock"
STATES = {"play": "running", "mute": "stopped", "bypass": "bypassed"}
TUNER = {"on": 1, "off": 0}


class EngineError(Exception):
    pass


class Engine:
    def __init__(self, path: str):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5)
        try:
            self.sock.connect(path)
        except OSError as e:
            raise EngineError(f"Guitarix is not running ({path}: {e.strerror})") from e
        self.reader = self.sock.makefile("rb")
        self.next_id = 0

    def notify(self, method: str, params: list) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def call(self, method: str, params: list | None = None):
        self.next_id += 1
        request_id = str(self.next_id)
        self.send({"jsonrpc": "2.0", "method": method, "params": params or [], "id": request_id})
        while True:
            line = self.reader.readline()
            if not line:
                raise EngineError(f"engine closed the connection during {method}")
            msg = json.loads(line)
            if msg.get("id") != request_id:
                continue  # a notification the engine pushed meanwhile
            if "error" in msg:
                raise EngineError(f"{method} failed: {msg['error']}")
            return msg["result"]

    def send(self, msg: dict) -> None:
        self.sock.sendall((json.dumps(msg) + "\n").encode())

    def current(self) -> tuple[str, str]:
        r = self.call("get", ["system.current_bank", "system.current_preset"])
        return r["system.current_bank"], r["system.current_preset"]

    def set_preset(self, bank: str, preset: str) -> str:
        self.notify("setpreset", [bank, preset])
        _, now = self.current()
        if now != preset:
            raise EngineError(f"asked for preset {preset}, engine is on {now}")
        return now


def key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def run(engine: Engine, args: list[str]) -> str:
    cmd = args[0]
    if cmd == "preset" and len(args) == 1:
        return engine.current()[1]
    if cmd in ("preset", "next", "previous"):
        bank, now = engine.current()
        presets = engine.call("presets", [bank])
        if not presets:
            raise EngineError(f"bank {bank} has no presets")
        if cmd == "preset":
            wanted = " ".join(args[1:])
            matches = [p for p in presets if key(p) == key(wanted)]
            if len(matches) != 1:
                raise EngineError(f"no preset '{wanted}' in {bank}; presets: {', '.join(presets)}")
            return engine.set_preset(bank, matches[0])
        step = 1 if cmd == "next" else -1
        index = presets.index(now) if now in presets else (-1 if step == 1 else 0)
        return engine.set_preset(bank, presets[(index + step) % len(presets)])
    if cmd in STATES:
        engine.notify("setstate", [STATES[cmd]])
        state = engine.call("getstate")
        if state != STATES[cmd]:
            raise EngineError(f"asked for {STATES[cmd]}, engine is {state}")
        return state
    if cmd == "tuner":
        engine.notify("switch_tuner", [TUNER[args[1]]])
        return f"tuner {args[1]}"
    raise AssertionError(cmd)


def valid(args: list[str]) -> bool:
    if not args:
        return False
    cmd = args[0]
    if cmd == "preset":
        return True
    if cmd in ("next", "previous") or cmd in STATES:
        return len(args) == 1
    if cmd == "tuner":
        return len(args) == 2 and args[1] in TUNER
    return False


def main(argv: list[str]) -> int:
    path = DEFAULT_SOCKET
    if argv[:1] == ["--socket"] and len(argv) >= 2:
        path, argv = argv[1], argv[2:]
    if not valid(argv):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        print(run(Engine(path), argv))
    except (EngineError, OSError) as e:
        print(f"gx: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
