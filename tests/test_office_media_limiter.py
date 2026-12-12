"""The office safety limiter, ``pi/office-media/limiter/office-limiter.conf``.

On 2026-12-08 the SMSL left PipeWire while the DAC was on another input. With
``node.dont-reconnect = true`` the limiter's output stayed unlinked after the
SMSL came back, and the speakers were silent until it was linked by hand.

WirePlumber 0.5.8 (``linking/find-defined-target.lua``, ``prepare-link.lua``):
with ``node.dont-fallback`` and ``node.linger`` the stream waits, unlinked,
while its target is absent; without ``node.dont-reconnect`` it is linked again
when the target returns. Without ``node.linger`` WirePlumber destroys it.
"""

import re
from pathlib import Path

CONF = Path(__file__).resolve().parent.parent / "pi" / "office-media" / "limiter" / "office-limiter.conf"
SMSL = "alsa_output.usb-SMSL_SMSL_USB_AUDIO-00.analog-stereo"


def playback_props() -> str:
    match = re.search(r"playback\.props\s*=\s*\{(.*?)\}", CONF.read_text(), re.DOTALL)
    assert match, "no playback.props block"
    return match.group(1)


def prop(name: str) -> str | None:
    match = re.search(rf"^\s*{re.escape(name)}\s*=\s*(\S+)", playback_props(), re.MULTILINE)
    return match.group(1).strip('"') if match else None


def test_limiter_output_targets_the_smsl():
    assert prop("target.object") == SMSL


def test_limiter_output_relinks_when_the_smsl_returns():
    assert prop("node.dont-reconnect") in (None, "false")


def test_limiter_output_waits_instead_of_falling_back():
    """Falling back would play the limiter's output into another sink."""
    assert prop("node.dont-fallback") == "true"
    assert prop("node.linger") == "true"
