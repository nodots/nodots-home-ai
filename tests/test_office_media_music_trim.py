"""The music trim sink, ``pi/office-media/limiter/office-music.conf``.

On 2026-12-11 music from Sendspin at MA volume 0.62 entered ``office_limiter``
peaking at -6.3 dBFS (RMS -17.6) and left at -25.0 dBFS (RMS -33.3): about
19 dB of limiting, which the owner heard as bad sound. ``office_music`` takes
20 dB off music before the limiter. It is the default sink, so Sendspin and
AirPlay play into it; Guitarix links to ``office_limiter`` directly.
"""

import copy
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONF = ROOT / "pi" / "office-media" / "limiter" / "office-music.conf"
FIXTURE = ROOT / "tests" / "fixtures" / "office-media" / "pw-dump-2026-12-08.json"
sys.path.insert(0, str(ROOT / "pi" / "office-media" / "input"))
import office_input_agent as agent  # noqa: E402


def block(name: str) -> str:
    match = re.search(rf"{name}\s*=\s*\{{(.*?)\}}", CONF.read_text(), re.S)
    assert match, f"no {name} block"
    return match.group(1)


def prop(text: str, name: str) -> str | None:
    match = re.search(rf"^\s*{re.escape(name)}\s*=\s*(\S+)", text, re.M)
    return match.group(1).strip('"') if match else None


def test_both_channels_lose_20_db():
    mults = re.findall(r'"Mult"\s*=\s*([0-9.]+)', CONF.read_text())
    assert [float(m) for m in mults] == [0.1, 0.1]


def test_capture_is_the_office_music_sink():
    capture = block("capture.props")
    assert prop(capture, "node.name") == "office_music"
    assert prop(capture, "media.class") == "Audio/Sink"


def test_output_feeds_the_limiter_and_waits_for_it():
    playback = block("playback.props")
    assert prop(playback, "node.name") == "office_music.output"
    assert prop(playback, "target.object") == "office_limiter"
    assert prop(playback, "node.dont-fallback") == "true"
    assert prop(playback, "node.linger") == "true"
    assert prop(playback, "node.dont-reconnect") in (None, "false")


# --- input agent: music now arrives through office_music ---------------------


def add_node(dump: list[dict], oid: int, name: str, media_class: str, state: str) -> None:
    dump.append({"id": oid, "type": "PipeWire:Interface:Node",
                 "info": {"state": state, "props": {"node.name": name, "media.class": media_class}}})


def add_link(dump: list[dict], lid: int, out_node: int, in_node: int) -> None:
    dump.append({"id": lid, "type": "PipeWire:Interface:Link",
                 "info": {"output-node-id": out_node, "input-node-id": in_node}})


def with_music_sink(stream_state: str) -> list[dict]:
    """The 2026-12-08 dump plus office_music between a player stream and the limiter."""
    dump = copy.deepcopy(json.loads(FIXTURE.read_text()))
    limiter = agent.node_id(dump, agent.LIMITER)
    add_node(dump, 9001, "office_music", "Audio/Sink", "running")
    add_node(dump, 9002, "office_music.output", "Stream/Output/Audio", "running")
    add_node(dump, 9003, "alsa_playback.python3.13", "Stream/Output/Audio", stream_state)
    add_link(dump, 9101, 9003, 9001)
    add_link(dump, 9102, 9002, limiter)
    return dump


def test_music_into_office_music_counts_as_other_playback():
    assert agent.other_playback(with_music_sink("running")) is True


def test_office_music_output_alone_is_not_other_playback():
    """office_music.output runs whenever the chain runs, music or not."""
    assert agent.other_playback(with_music_sink("idle")) is False
