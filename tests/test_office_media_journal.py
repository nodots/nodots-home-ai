"""Persistent logs for the office-media Pi's voice satellite.

Raspberry Pi OS ships ``/usr/lib/systemd/journald.conf.d/40-rpi-volatile-storage.conf``
(``Storage=volatile``, package raspberrypi-sys-mods), so the journal was lost at
every reboot. ``pi/office-media/journald/90-persistent.conf`` goes to
``/etc/systemd/journald.conf.d/`` and overrides it; its size cap limits SD-card
use. The wyoming-satellite and wyoming-microwakeword user units log to the
journal, which timestamps each line; their old append-to-file logs had no
timestamps.
"""

import configparser
from pathlib import Path

PI_DIR = Path(__file__).resolve().parent.parent / "pi" / "office-media"
JOURNALD_CONF = PI_DIR / "journald" / "90-persistent.conf"
SATELLITE_UNITS = [
    PI_DIR / "voice-satellite" / "wyoming-satellite.service",
    PI_DIR / "voice-satellite" / "wyoming-microwakeword.service",
]


def load(path: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, strict=True)
    parser.optionxform = str
    with path.open() as handle:
        parser.read_file(handle)
    return parser


def test_journald_storage_is_persistent():
    assert load(JOURNALD_CONF)["Journal"]["Storage"] == "persistent"


def test_journald_size_is_capped():
    assert load(JOURNALD_CONF)["Journal"]["SystemMaxUse"] == "200M"


def test_journald_dropin_sorts_after_rpi_volatile():
    assert JOURNALD_CONF.name > "40-rpi-volatile-storage.conf"


def test_satellite_units_log_to_journal():
    for unit in SATELLITE_UNITS:
        service = load(unit)["Service"]
        assert service["StandardOutput"] == "journal", unit.name
        assert service["StandardError"] == "journal", unit.name
