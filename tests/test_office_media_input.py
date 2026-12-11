"""The office-media Pi's instrument input: ``pi/office-media/input/``.

- ``office-instrument-in.conf``: a filter-chain mixer ``office_instrument_in``
  with three inputs (JAM, Scarlett input 1, Scarlett input 2) and one mono
  output, linked to Guitarix by ``guitarix-engine``.
- ``office_input_agent.py``: meters the three inputs, routes the one being
  played to Guitarix, sets its gain toward a target peak, and holds the
  ``office_limiter`` volume at 1.0.

On 2026-12-08 the Scarlett mics had to be linked to Guitarix by hand, and the
guitar was nearly silent at the speakers because Sendspin's hardware volume
had left ``office_limiter`` at 0.30 (-31 dB).
"""

import copy
import json
import math
import re
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
INPUT = ROOT / "pi" / "office-media" / "input"
MIXER_CONF = INPUT / "office-instrument-in.conf"
AGENT_UNIT = INPUT / "office-input-agent.service"
FIXTURE = ROOT / "tests" / "fixtures" / "office-media" / "pw-dump-2026-12-08.json"

sys.path.insert(0, str(INPUT))
import office_input_agent as agent  # noqa: E402

SILENT = -90.0


def db(gain: float) -> float:
    return 20 * math.log10(gain) if gain > 0 else -math.inf


def run(selector, seconds, jam=SILENT, mic1=SILENT, mic2=SILENT, other=False, start=0.0):
    """Feed 100 ms blocks for `seconds`; return (end time, last gains)."""
    gains = None
    t = start
    for _ in range(int(round(seconds * 10))):
        t += 0.1
        gains = selector.update(t, jam, mic1, mic2, other)
    return t, gains


# --- mixer config -------------------------------------------------------------


def test_mixer_has_three_inputs_and_a_mono_output():
    text = MIXER_CONF.read_text()
    assert 'node.name = "office_instrument_in"' in text
    assert 'node.name = "office_instrument_in.output"' in text
    assert re.search(r'inputs\s*=\s*\[\s*"mix:In 1"\s+"mix:In 2"\s+"mix:In 3"\s*\]', text)
    assert re.search(r'outputs\s*=\s*\[\s*"mix:Out"\s*\]', text)
    assert re.search(r"audio\.position\s*=\s*\[\s*AUX0 AUX1 AUX2\s*\]", text)
    assert re.search(r"audio\.position\s*=\s*\[\s*MONO\s*\]", text)


def test_mixer_is_not_a_sink_and_does_not_autoconnect():
    """An Audio/Sink could become the default or fallback sink for music."""
    text = MIXER_CONF.read_text()
    assert "Audio/Sink" not in text
    assert 'media.class = "Stream/Input/Audio"' in text
    assert len(re.findall(r"node\.autoconnect\s*=\s*false", text)) == 2


def test_mixer_starts_with_jam_only():
    """Without the agent, the rig behaves as before: JAM at unity, mics off."""
    text = MIXER_CONF.read_text()
    assert re.search(r'"Gain 1"\s*=\s*1\.0\b', text)
    assert re.search(r'"Gain 2"\s*=\s*0\.0\b', text)
    assert re.search(r'"Gain 3"\s*=\s*0\.0\b', text)


# --- selector: which input reaches Guitarix -------------------------------------


def test_starts_on_jam_at_unity_with_mics_off():
    gains = agent.Selector().update(0.1, SILENT, SILENT, SILENT, False)
    assert gains.jam == 1.0 and gains.mic1 == 0.0 and gains.mic2 == 0.0


def test_mics_take_over_when_played_and_jam_idle():
    s = agent.Selector()
    _, gains = run(s, 1, mic1=-20, mic2=-22)
    assert gains.jam == 0.0
    assert gains.mic1 > 0 and gains.mic1 == gains.mic2


def test_jam_wins_while_played_even_with_loud_mics():
    """The mics hear the speakers playing the electric guitar."""
    s = agent.Selector()
    _, gains = run(s, 5, jam=-20, mic1=-10, mic2=-10)
    assert gains.jam > 0 and gains.mic1 == 0.0 and gains.mic2 == 0.0


def test_jam_returns_at_once_when_played():
    s = agent.Selector()
    t, _ = run(s, 1, mic1=-20, mic2=-20)
    _, gains = run(s, 0.1, jam=-20, mic1=-20, mic2=-20, start=t)
    assert gains.jam > 0 and gains.mic1 == 0.0


def test_mics_wait_for_the_hold_after_jam_stops():
    s = agent.Selector()
    t, _ = run(s, 2, jam=-20)
    t, gains = run(s, agent.HOLD_S - 1, mic1=-20, mic2=-20, start=t)
    assert gains.mic1 == 0.0, "mics must not take over inside the hold"
    _, gains = run(s, 1.5, mic1=-20, mic2=-20, start=t)
    assert gains.mic1 > 0 and gains.jam == 0.0


def test_mics_stay_off_while_other_audio_plays():
    """Music from the speakers into the mics would loop back through Guitarix."""
    s = agent.Selector()
    _, gains = run(s, 2, mic1=-15, mic2=-15, other=True)
    assert gains.mic1 == 0.0 and gains.mic2 == 0.0


def test_mics_drop_when_other_audio_starts():
    s = agent.Selector()
    t, gains = run(s, 1, mic1=-20, mic2=-20)
    assert gains.mic1 > 0
    _, gains = run(s, 0.1, mic1=-20, mic2=-20, other=True, start=t)
    assert gains.mic1 == 0.0 and gains.mic2 == 0.0


def test_silence_keeps_the_last_choice():
    s = agent.Selector()
    t, _ = run(s, 1, mic1=-20, mic2=-20)
    _, gains = run(s, 30, start=t)
    assert gains.mic1 > 0 and gains.jam == 0.0


def test_mic_noise_floor_does_not_switch():
    """2026-12-08: the idle Scarlett mics peaked at -54 to -70 dBFS."""
    s = agent.Selector()
    _, gains = run(s, 5, mic1=-54, mic2=-55.5)
    assert gains.jam == 1.0 and gains.mic1 == 0.0


def test_jam_noise_floor_does_not_count_as_playing():
    """2026-11-28: a guitar at full volume with muted strings read -71 to -77 dBFS."""
    s = agent.Selector()
    t, _ = run(s, 1, mic1=-20, mic2=-20)
    _, gains = run(s, 2, jam=-71, mic1=-20, mic2=-20, start=t)
    assert gains.mic1 > 0 and gains.jam == 0.0


# --- automatic gain -----------------------------------------------------------


def test_quiet_input_is_raised_toward_the_target():
    s = agent.Selector()
    _, gains = run(s, 10, jam=-30)
    assert db(gains.jam) > 6


def test_boost_is_capped():
    s = agent.Selector()
    _, gains = run(s, 120, jam=-45)
    assert math.isclose(db(gains.jam), agent.MAX_BOOST_DB, abs_tol=0.01)


def test_hot_input_is_cut_quickly():
    """2026-11-28: the JAM clipped at 0.0 dBFS."""
    s = agent.Selector()
    _, gains = run(s, 2, jam=0.0)
    assert db(gains.jam) <= agent.TARGET_DB + 0.5


def test_cut_is_capped():
    s = agent.Selector()
    _, gains = run(s, 120, jam=40.0)
    assert math.isclose(db(gains.jam), agent.MAX_CUT_DB, abs_tol=0.01)


def test_gain_settles_at_the_target():
    s = agent.Selector()
    _, gains = run(s, 120, jam=-20)
    assert math.isclose(db(gains.jam), agent.TARGET_DB - (-20), abs_tol=0.5)


def test_gain_holds_through_silence():
    s = agent.Selector()
    t, gains = run(s, 120, jam=-20)
    before = gains.jam
    _, gains = run(s, 30, start=t)
    assert gains.jam == before


def test_mics_share_one_gain_and_sum_below_the_target():
    """Two mics on one guitar sum: each gets half, so the pair peaks near the target."""
    s = agent.Selector()
    _, gains = run(s, 120, mic1=-20, mic2=-26)
    assert gains.mic1 == gains.mic2
    assert math.isclose(db(gains.mic1) + 6.02, agent.TARGET_DB - (-20), abs_tol=0.5)


def test_gain_is_never_above_the_cap_on_any_input():
    s = agent.Selector()
    for jam, mic in ((-60, -60), (-45, -10), (-90, -45)):
        _, gains = run(s, 30, jam=jam, mic1=mic, mic2=mic)
        for g in (gains.jam, gains.mic1, gains.mic2):
            assert g <= 10 ** (agent.MAX_BOOST_DB / 20) + 1e-9


# --- metering and PipeWire helpers ------------------------------------------------


def test_peak_db_of_int16_blocks():
    assert math.isclose(agent.peak_db(np.array([0, 16384, -8192], dtype=np.int16)), -6.02, abs_tol=0.01)
    assert agent.peak_db(np.zeros(10, dtype=np.int16)) == agent.FLOOR_DB


def test_other_playback_is_false_on_the_real_dump():
    """Real pw-dump, 2026-12-08: Shairport suspended, only Guitarix feeding the limiter."""
    dump = json.loads(FIXTURE.read_text())
    assert agent.other_playback(dump) is False


def test_other_playback_sees_a_running_stream_into_the_limiter():
    dump = json.loads(FIXTURE.read_text())
    running = copy.deepcopy(dump)
    for obj in running:
        if obj["type"].endswith("Node") and obj["info"]["props"].get("node.name") == "Shairport Sync":
            obj["info"]["state"] = "running"
    assert agent.other_playback(running) is True


def test_other_playback_ignores_running_streams_elsewhere():
    """output.xvf-aec-reference runs all the time into the XVF3800, not the limiter."""
    dump = json.loads(FIXTURE.read_text())
    names = {o["id"]: o["info"]["props"].get("node.name") for o in dump if o["type"].endswith("Node")}
    assert "output.xvf-aec-reference" in names.values()
    assert agent.other_playback(dump) is False


def test_parse_volume():
    """The value read on the Pi on 2026-12-08."""
    assert agent.parse_volume("Volume: 0.30\n") == 0.30
    assert agent.parse_volume("Volume: 1.00 [MUTED]\n") == 1.00


def test_mixer_command_sets_all_three_gains_by_name():
    cmd = agent.mixer_command(agent.Gains(jam=1.0, mic1=0.25, mic2=0.25))
    assert cmd[:4] == ["pw-cli", "set-param", "office_instrument_in", "Props"]
    assert cmd[4] == '{ params = [ "mix:Gain 1" 1.000000 "mix:Gain 2" 0.250000 "mix:Gain 3" 0.250000 ] }'


def test_meter_command_never_falls_back_to_another_source():
    """A missing JAM must not silently meter the default source instead."""
    cmd = agent.meter_command(agent.JAM_SOURCE, 1)
    assert "--raw" in cmd and f"--target={agent.JAM_SOURCE}" in cmd
    props = cmd[cmd.index("-P") + 1]
    assert "node.dont-fallback = true" in props


# --- unit ---------------------------------------------------------------------


def test_agent_unit_runs_the_agent_and_restarts():
    text = AGENT_UNIT.read_text()
    assert "ExecStart=/usr/bin/python3 -u %h/.local/share/office-input/office_input_agent.py" in text
    assert "Restart=on-failure" in text
    assert "WantedBy=default.target" in text


def test_node_id_from_the_real_dump():
    dump = json.loads(FIXTURE.read_text())
    assert agent.node_id(dump, "office_limiter") == 56
    assert agent.node_id(dump, "no_such_node") is None


def test_gains_differ_on_switch_and_on_steps_over_a_quarter_db():
    a = agent.Gains(jam=1.0, mic1=0.0, mic2=0.0)
    assert agent.gains_differ(a, agent.Gains(jam=0.0, mic1=0.5, mic2=0.5))
    assert not agent.gains_differ(a, agent.Gains(jam=10 ** (0.2 / 20), mic1=0.0, mic2=0.0))
    assert agent.gains_differ(a, agent.Gains(jam=10 ** (0.3 / 20), mic1=0.0, mic2=0.0))


def test_room_sound_at_minus_38_does_not_switch():
    """2026-12-08 21:40: at agent start, with no playing asked for, the agent
    switched to the mics at -39.7/-38.0 dBFS (threshold then -40)."""
    s = agent.Selector()
    _, gains = run(s, 5, jam=-120.0, mic1=-39.7, mic2=-38.0)
    assert gains.jam == 1.0 and gains.mic1 == 0.0


# --- limiter output relink -----------------------------------------------------

UNLINKED = ROOT / "tests" / "fixtures" / "office-media" / "pw-dump-2026-12-11-limiter-unlinked.json"


def test_missing_limiter_links_on_the_real_unplugged_state():
    """Real pw-dump, 2026-12-11: the SMSL was moved to another USB port; WirePlumber
    left office_limiter.output unlinked although the SMSL sink was back."""
    dump = json.loads(UNLINKED.read_text())
    assert agent.missing_limiter_links(dump) == [
        ("office_limiter.output:output_FL", f"{agent.SMSL_SINK}:playback_FL"),
        ("office_limiter.output:output_FR", f"{agent.SMSL_SINK}:playback_FR"),
    ]


def test_no_limiter_links_missing_when_linked():
    """The 2026-12-08 dump has the limiter linked to the SMSL."""
    assert agent.missing_limiter_links(json.loads(FIXTURE.read_text())) == []


def test_no_limiter_links_while_the_smsl_is_absent():
    dump = [o for o in json.loads(UNLINKED.read_text())
            if (((o.get("info") or {}).get("props") or {}).get("node.name") != agent.SMSL_SINK)]
    assert agent.missing_limiter_links(dump) == []


def test_link_command_names_both_ports():
    assert agent.link_command(("a:out", "b:in")) == ["pw-link", "a:out", "b:in"]
