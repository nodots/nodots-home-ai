"""Chord recognition for the play-along coach, ``pi/office-media/coach/``.

Checked against synthesized guitar chords: each string a decaying tone with
harmonics at 1/k, in the voicings a guitarist plays.
"""

import io
import json
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

COACH = Path(__file__).resolve().parent.parent / "pi" / "office-media" / "coach"
sys.path.insert(0, str(COACH))
import chord_live
import chords

RATE = chords.RATE

# MIDI note numbers, low string first
VOICINGS = {
    "F": [41, 48, 53, 57, 60, 65],     # barre, 1st fret
    "C": [48, 52, 55, 60, 64],         # open
    "G": [43, 47, 50, 55, 59, 67],     # open
    "D": [50, 57, 62, 66],             # open
    "Am": [45, 52, 57, 60, 64],        # open
    "Em": [40, 47, 52, 55, 59, 64],    # open
    "Bb": [46, 53, 58, 62, 65],        # A-shape barre, 1st fret
    "E5": [40, 47, 52],                # power chord
    "A5": [45, 52, 57],
}


def strum(midi_notes, seconds=2.0, level_db=-20.0, seed=0):
    rng = np.random.default_rng(seed)
    t = np.arange(int(RATE * seconds)) / RATE
    x = np.zeros_like(t)
    for n in midi_notes:
        f0 = 440.0 * 2 ** ((n - 69) / 12)
        for k in range(1, 9):
            if f0 * k < RATE / 2:
                x += np.sin(2 * np.pi * f0 * k * t + rng.uniform(0, 2 * np.pi)) / k
    x *= np.exp(-t / 1.5)
    x += rng.normal(0, 1e-4, len(x))
    return x / np.sqrt(np.mean(x**2)) * 10 ** (level_db / 20)


def middle_frame(x):
    start = (len(x) - chords.FRAME) // 3
    return x[start:start + chords.FRAME]


@pytest.mark.parametrize("name", list(VOICINGS))
def test_classify_names_each_chord(name):
    assert chords.classify(middle_frame(strum(VOICINGS[name])))[0] == name


@pytest.mark.parametrize("level_db", [-40.0, -6.0])
@pytest.mark.parametrize("name", ["F", "C", "E5", "Am"])
def test_classify_does_not_depend_on_level(name, level_db):
    assert chords.classify(middle_frame(strum(VOICINGS[name], level_db=level_db)))[0] == name


def test_silence_is_no_chord():
    assert chords.classify(np.zeros(chords.FRAME)) == ("N", 0.0)


def test_noise_is_no_chord():
    noise = np.random.default_rng(1).normal(0, 0.01, chords.FRAME)
    assert chords.classify(noise)[0] == "N"


def test_frame_length_is_checked():
    with pytest.raises(ValueError, match="expected 8192"):
        chords.chroma(np.zeros(100))


def test_segments_find_each_chord_and_its_time():
    x = np.concatenate([strum(VOICINGS[c], 2.0, seed=i) for i, c in enumerate(["F", "C", "G", "Am"])])
    segs = [s for s in chords.segments(x) if s[1] - s[0] >= 0.5]
    assert [s[2] for s in segs] == ["F", "C", "G", "Am"]
    for (start, _, _), expected in zip(segs, [0.0, 2.0, 4.0, 6.0]):
        assert start == pytest.approx(expected, abs=0.25)


def test_segments_mark_silence():
    x = np.concatenate([strum(VOICINGS["D"]), np.zeros(RATE * 2), strum(VOICINGS["D"], seed=3)])
    assert [s[2] for s in chords.segments(x)] == ["D", "N", "D"]


def test_stable_changes_need_consecutive_frames():
    seq = [("F", 0.9), ("A", 0.8), ("F", 0.9), ("F", 0.9), ("F", 0.9), ("C", 0.8), ("C", 0.8), ("C", 0.8)]
    assert [(i, n) for i, n, _ in chord_live.stable_changes(seq, stable=3)] == [(4, "F"), (7, "C")]


def test_live_reads_raw_float_samples():
    x = np.concatenate([strum(VOICINGS["F"]), strum(VOICINGS["C"], seed=2)]).astype("<f4")
    frames = list(chord_live.read_frames(io.BytesIO(x.tobytes())))
    assert len(frames) == (len(x) - chords.FRAME) // chords.HOP + 1
    got = [n for _, n, _ in chord_live.stable_changes(chords.classify(f) for f in frames)]
    assert got == ["F", "C"]


def test_chord_live_cli(tmp_path):
    x = np.concatenate([strum(VOICINGS["G"]), strum(VOICINGS["D"], seed=2)]).astype("<f4")
    out = subprocess.run(
        [sys.executable, str(COACH / "chord_live.py")], input=x.tobytes(), capture_output=True, check=True
    ).stdout.decode()
    assert [line.split()[1] for line in out.splitlines()] == ["G", "D"]


def test_chord_chart_cli_writes_json(tmp_path):
    x = np.concatenate([strum(VOICINGS[c], seed=i) for i, c in enumerate(["Em", "C"])])
    pcm = np.round(np.clip(x, -1, 1) * (2**31 - 1)).astype("<i4")
    wav = tmp_path / "song.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(4)
        w.setframerate(RATE)
        w.writeframes(np.repeat(pcm, 2).tobytes())
    out = tmp_path / "chart.json"
    subprocess.run([sys.executable, str(COACH / "chord_chart.py"), str(wav), str(out)], check=True, capture_output=True)
    chart = json.loads(out.read_text())
    assert [c["chord"] for c in chart if c["end"] - c["start"] >= 0.5] == ["Em", "C"]
    assert set(chart[0]) == {"start", "end", "chord"}


def test_min_score_lets_a_noisy_mix_through():
    """A decaying chord under broadband noise, like a guitar under drums.

    At the default min_score the tail, where the noise wins, is N; at 0.45 the chord holds.
    """
    rng = np.random.default_rng(5)
    x = strum(VOICINGS["G"], 4.0)
    x = x + rng.normal(0, np.sqrt(np.mean(x**2)) * 1.5, len(x))
    assert [c for _, _, c in chords.segments(x)] == ["G", "N"]
    assert [c for _, _, c in chords.segments(x, min_score=0.45)] == ["G"]


# --- song position (align.py) ---

import align
import coach
import coach_server


def drum_track(seconds, seed):
    """Noise bursts at random times in random bands: a rhythm the aligner can lock to."""
    rng = np.random.default_rng(seed)
    x = rng.normal(0, 1e-4, int(RATE * seconds))
    t = 0.0
    while t < seconds - 0.2:
        start = int(t * RATE)
        n = int(0.08 * RATE)
        burst = rng.normal(0, 0.2, n) * np.exp(-np.arange(n) / (0.02 * RATE))
        if rng.random() < 0.5:
            burst = np.convolve(burst, np.ones(8) / 8, mode="same")  # duller hit
        x[start:start + n] += burst
        t += rng.choice([0.125, 0.25, 0.375, 0.5])
    return x


@pytest.fixture(scope="module")
def song():
    x = drum_track(60, seed=11)
    return x, align.Aligner(align.features(x))


@pytest.mark.parametrize("end_s", [10.0, 31.5, 58.0])
def test_locate_finds_the_position_under_a_guitar(song, end_s):
    x, aligner = song
    drums = x[int((end_s - 6) * RATE):int(end_s * RATE)]
    level = 10 * np.log10(np.mean(drums**2))
    w = drums + strum(VOICINGS["F"], 6.0, level_db=level)  # guitar as loud as the band
    start, confidence = aligner.locate(align.features(w))
    assert start == pytest.approx(end_s - 6, abs=0.021)
    assert confidence >= align.MIN_CONFIDENCE


def test_locate_rejects_audio_that_is_not_the_song(song):
    _, aligner = song
    other = drum_track(6, seed=99)
    assert aligner.locate(align.features(other))[0] is None
    assert aligner.locate(align.features(strum(VOICINGS["G"], 6.0)))[0] is None


def test_locate_needs_a_window_shorter_than_the_reference(song):
    _, aligner = song
    with pytest.raises(ValueError, match="need 50"):
        aligner.locate(align.features(np.zeros(RATE // 2)))


# --- coach logic (coach.py) ---

CHART = coach.Chart([
    {"start": 0.0, "end": 4.0, "chord": "F"},
    {"start": 4.0, "end": 6.0, "chord": "E5"},
    {"start": 6.0, "end": 8.0, "chord": "N"},
    {"start": 8.0, "end": 10.0, "chord": "Em"},
])


@pytest.mark.parametrize("song_chord,played,expected", [
    ("F", "F", True), ("F", "F5", True), ("E5", "E", True), ("E5", "Em", True),
    ("Em", "E", False), ("F", "C", False), ("C#", "C#m", False), ("N", "F", False), ("F", "N", False),
])
def test_chords_match(song_chord, played, expected):
    assert coach.chords_match(song_chord, played) is expected


def test_root_and_quality_rejects_other_names():
    with pytest.raises(ValueError):
        coach.root_and_quality("H7")


def test_chart_lookup():
    assert [CHART.at(t) for t in (0.0, 3.9, 4.0, 7.0, 9.0, 10.5)] == ["F", "F", "E5", "N", "Em", "N"]
    assert CHART.next_change(1.0) == ("E5", 3.0)
    assert CHART.between(3.5, 4.5) == {"F", "E5"}
    assert CHART.next_change(9.0) is None


def test_coach_needs_two_agreeing_alignments():
    c = coach.Coach("Song", CHART)
    c.offer_position(2.0, 100.0)
    assert c.tick(100.0)["position"] is None
    c.offer_position(3.0, 101.0)
    assert c.tick(101.0)["position"] == 3.0
    c.offer_position(9.0, 102.0)        # a jump: held until confirmed
    assert c.tick(102.0)["position"] == 4.0


def test_coach_scores_played_chords_with_tolerance():
    c = coach.Coach("Song", CHART)
    c.offer_position(1.0, 0.0)
    c.offer_position(2.0, 1.0)
    c.set_played("F")
    snap = c.tick(1.0)
    assert (snap["song"], snap["played"], snap["match"], snap["next"]) == ("F", "F", True, {"chord": "E5", "in": 2.0})
    # 0.5 s into E5 the F still counts: the detector lags the guitar
    assert c.tick(3.5)["match"] is True
    c.set_played("C")
    assert c.tick(3.6)["match"] is False
    assert (c.checked, c.matched) == (3, 2)


def test_coach_position_goes_stale_and_a_restart_resets_the_score():
    c = coach.Coach("Song", CHART)
    c.offer_position(1.0, 0.0)
    c.offer_position(2.0, 1.0)
    c.set_played("F")
    c.tick(1.5)
    assert c.tick(1.0 + coach.POSITION_TTL_S + 0.1)["position"] is None
    c.offer_position(0.5, 20.0)
    c.offer_position(1.5, 21.0)
    assert (c.checked, c.matched) == (0, 0)


# --- HTTP (coach_server.py) ---

def test_server_serves_state_and_events():
    import urllib.request

    state = coach_server.State(coach.Coach("Song", CHART))
    state.snapshot = {"title": "Song", "song": "F"}
    server = coach_server.serve(state, 0)
    port = server.server_address[1]
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/state", timeout=5) as r:
            assert json.loads(r.read()) == {"title": "Song", "song": "F"}
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/events", timeout=5) as r:
            assert r.headers["Content-Type"] == "text/event-stream"
            line = r.readline().decode()
            assert line.startswith("data: ")
            assert json.loads(line[6:]) == {"title": "Song", "song": "F"}
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/nope", timeout=5)
    finally:
        server.shutdown()
