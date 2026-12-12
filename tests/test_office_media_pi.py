"""The office-media Pi's Sendspin player unit, as installed on the Pi.

``pi/office-media/sendspin.service`` is a copy of
``~/.config/systemd/user/sendspin.service`` on the Pi. It must run the
``sendspin`` daemon from the user venv, name the player ``Office`` (the Music
Assistant player and the ``media_player.office`` entity follow from it), and
play through PipeWire: the XVF3800 echo reference planned for this Pi needs the
stream inside PipeWire, and ``hw:`` output would bypass it.
"""

import configparser
import shlex
from pathlib import Path

UNIT = Path(__file__).resolve().parent.parent / "pi" / "office-media" / "sendspin.service"


def load_unit() -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, strict=True)
    parser.optionxform = str
    with UNIT.open() as handle:
        parser.read_file(handle)
    return parser


def exec_args() -> list[str]:
    return shlex.split(load_unit()["Service"]["ExecStart"])


def option(args: list[str], name: str) -> str:
    index = args.index(name)
    return args[index + 1]


def test_unit_runs_sendspin_daemon_from_user_venv():
    args = exec_args()
    assert args[0] == "%h/.local/share/sendspin-venv/bin/sendspin"
    assert args[1] == "daemon"


def test_unit_names_player_office():
    assert option(exec_args(), "--name") == "Office"


def test_unit_plays_through_pipewire():
    assert option(exec_args(), "--audio-device") == "pipewire"


def test_unit_is_a_restarting_user_service():
    unit = load_unit()
    assert unit["Service"]["Restart"] == "on-failure"
    assert unit["Install"]["WantedBy"] == "default.target"


def test_unit_uses_software_volume():
    """With hardware volume, Sendspin sets the default sink's volume, which is
    office_limiter: on 2026-12-08 it left the limiter at 0.30 (-31 dB) for
    every source, Guitarix and AirPlay included. Software volume scales only
    Sendspin's own stream."""
    assert option(exec_args(), "--hardware-volume") == "false"
