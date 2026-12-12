"""``guitar-remote tv-on`` on the office-media Pi.

``pi/office-media/guitar-remote`` is a copy of ``~/bin/guitar-remote``. On
2026-12-11 ACTIVE_SOURCE sent to the TV alone (``--to 0``) did not switch the
TCL to HDMI 1; sent as a broadcast (``--to 15``) it did. CEC defines Active
Source as a broadcast message.
"""

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "pi" / "office-media" / "guitar-remote"


def run_tv_on(tmp_path: Path) -> tuple[subprocess.CompletedProcess, list[str]]:
    # The script puts $HOME/bin first on PATH, so a stub cec-ctl there records each call.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "cec-ctl.log"
    stub = bin_dir / "cec-ctl"
    stub.write_text(f'#!/bin/bash\necho "$*" >> "{log}"\necho "Sequence: 1"\n')
    stub.chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "SSH_ORIGINAL_COMMAND": "tv-on"}
    result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=False)
    return result, log.read_text().splitlines()


def test_tv_on_wakes_tv(tmp_path):
    result, calls = run_tv_on(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "-d0 --to 0 --image-view-on" in calls


def test_tv_on_broadcasts_active_source(tmp_path):
    result, calls = run_tv_on(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "-d0 --to 15 --active-source phys-addr=1.0.0.0" in calls


def run_remote(tmp_path: Path, command: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    # Stubs for gx and systemctl in $HOME/bin record their arguments, one call per line.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / "calls.log"
    for name in ("gx", "systemctl"):
        stub = bin_dir / name
        stub.write_text(f'#!/bin/bash\necho "{name} $*" >> "{log}"\n'
                        '[ "$1" = "--user" ] && [ "$2" = "is-active" ] && echo active\n'
                        'exit 0\n')
        stub.chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "SSH_ORIGINAL_COMMAND": command}
    result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=False)
    calls = log.read_text().splitlines() if log.exists() else []
    return result, calls


def test_gx_passes_words_through(tmp_path):
    result, calls = run_remote(tmp_path, "gx preset act we act")
    assert result.returncode == 0, result.stderr
    assert calls == ["gx preset act we act"]


def test_gx_does_not_expand_globs_or_shell(tmp_path):
    for command in ("gx preset *", "gx preset $(touch pwned)", "gx preset a;touch pwned", "gx preset `id`"):
        result, calls = run_remote(tmp_path, command)
        assert result.returncode == 2, command
        assert not any(c.startswith("gx") for c in calls), command
    assert not (tmp_path / "pwned").exists()


def test_gx_accepts_apostrophes_and_periods(tmp_path):
    result, calls = run_remote(tmp_path, "gx preset rock'n roll.")
    assert result.returncode == 0, result.stderr
    assert calls == ["gx preset rock'n roll."]


def test_guitarix_start_starts_engine_and_ui(tmp_path):
    result, calls = run_remote(tmp_path, "guitarix-start")
    assert result.returncode == 0, result.stderr
    assert "systemctl --user start guitarix-engine.service guitarix-webui.service" in calls
    assert result.stdout.strip() == "guitarix started"


def test_guitarix_stop_stops_engine_and_ui(tmp_path):
    result, calls = run_remote(tmp_path, "guitarix-stop")
    assert result.returncode == 0, result.stderr
    assert "systemctl --user stop guitarix-engine.service guitarix-webui.service" in calls
    assert result.stdout.strip() == "guitarix stopped"
