"""Chord recognition from audio: chroma vectors matched against chord templates.

Shared by ``chord_chart.py`` (a recording -> a timed chord chart) and
``chord_live.py`` (the JAM input -> the chord being played now).

Chords are major, minor and power (root + fifth) chords on the 12 roots, plus
"N" for no chord. Names use flats except F#: C, C#, D, Eb, E, F, F#, G, Ab, A,
Bb, B, with "m" for minor and "5" for power chords.
"""

import numpy as np

NOTE_NAMES = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")
QUALITIES = {"": (0, 4, 7), "m": (0, 3, 7), "5": (0, 7)}
NO_CHORD = "N"

RATE = 48000
FRAME = 8192          # 171 ms at 48 kHz: resolves semitones down to about 140 Hz
HOP = 4800            # 100 ms
FMIN, FMAX = 70.0, 2000.0
# Below this frame rms (dBFS) a frame is "N".
SILENCE_DB = -50.0
# Below this template match a frame is "N". White noise scores about 0.56.
MIN_SCORE = 0.7
# A power chord's notes are a subset of the major and minor triads on its root,
# so a triad with a weak third ties with it; the triad wins ties.
POWER_BIAS = 0.02


# A plucked string's harmonics land on other pitch classes (the 3rd on the fifth,
# the 5th on the major third), so each chord tone's template includes them.
HARMONICS = 6
HARMONIC_DECAY = 0.6


def _note_profile(pc):
    p = np.zeros(12)
    for k in range(1, HARMONICS + 1):
        p[(pc + round(12 * np.log2(k))) % 12] += HARMONIC_DECAY ** (k - 1)
    return p


def _chord_table():
    names, templates = [], []
    for quality, intervals in QUALITIES.items():
        for root in range(12):
            t = sum(_note_profile((root + i) % 12) for i in intervals)
            t = t - t.mean()
            names.append(NOTE_NAMES[root] + quality)
            templates.append(t / np.linalg.norm(t))
    return names, np.array(templates)


CHORD_NAMES, TEMPLATES = _chord_table()
_BIAS = np.array([POWER_BIAS if name.endswith("5") else 0.0 for name in CHORD_NAMES])
STATES = (*CHORD_NAMES, NO_CHORD)


def _pitch_class_weights(frame_len=FRAME, rate=RATE):
    """(bin indexes, 12 x bins weights): each FFT bin shared between its nearest pitch classes."""
    freqs = np.fft.rfftfreq(frame_len, 1 / rate)
    bins = np.flatnonzero((freqs >= FMIN) & (freqs <= FMAX))
    midi = 69 + 12 * np.log2(freqs[bins] / 440.0)
    weights = np.zeros((12, len(bins)))
    nearest = np.round(midi)
    # cos^2 falloff to zero half a semitone away
    w = np.cos(np.pi * (midi - nearest)) ** 2
    weights[nearest.astype(int) % 12, np.arange(len(bins))] = w
    return bins, weights


_BINS, _WEIGHTS = _pitch_class_weights()
_WINDOW = np.hanning(FRAME)


def chroma(frame):
    """12-element chroma of one FRAME-sample frame, unit length (zeros for silence), and its rms in dBFS."""
    if len(frame) != FRAME:
        raise ValueError(f"frame has {len(frame)} samples, expected {FRAME}")
    rms_db = 10 * np.log10(np.mean(frame**2) + 1e-30)
    mag = np.abs(np.fft.rfft(frame * _WINDOW))[_BINS]
    # Linear magnitude: log compression flattened the harmonics, so the
    # harmonic templates no longer told E from E5.
    c = _WEIGHTS @ mag
    n = np.linalg.norm(c)
    return (c / n if n > 0 else c), rms_db


def scores(c):
    """Correlation of a chroma with every chord template, in CHORD_NAMES order.

    Both are mean-centered, so a flat chroma (noise) scores near 0 for every chord.
    """
    c = c - c.mean()
    n = np.linalg.norm(c)
    if n == 0:
        return np.zeros(len(TEMPLATES))
    return TEMPLATES @ (c / n) - _BIAS


def frames(x, hop=HOP):
    """Successive FRAME-sample frames of x, HOP apart."""
    for start in range(0, len(x) - FRAME + 1, hop):
        yield start, x[start:start + FRAME]


def classify(frame):
    """(chord name, score) for one frame; "N" when it is silent or matches nothing well."""
    c, rms_db = chroma(frame)
    if rms_db < SILENCE_DB:
        return NO_CHORD, 0.0
    s = scores(c)
    best = int(np.argmax(s))
    if s[best] < MIN_SCORE:
        return NO_CHORD, float(s[best])
    return CHORD_NAMES[best], float(s[best])


def emissions(x, min_score=MIN_SCORE):
    """Per-frame log-likelihoods for STATES, and frame start times in seconds.

    "N" scores min_score: a full band mix (drums, bass, vocals) scores lower
    than a guitar alone, so a chart of a record needs a lower min_score.
    """
    rows, times = [], []
    for start, frame in frames(x):
        c, rms_db = chroma(frame)
        s = scores(c)
        silent = rms_db < SILENCE_DB
        # Sharpen correlations into likelihoods; N scores min_score, or 1 when silent.
        row = np.append(s, 1.0 if silent else min_score) * 20.0
        if silent:
            row[:-1] = 0.0
        rows.append(row)
        times.append(start / RATE)
    return np.array(rows), np.array(times)


def viterbi(log_emit, switch_penalty=8.0):
    """Most likely state path when every change of chord costs switch_penalty."""
    n, k = log_emit.shape
    score = log_emit[0].copy()
    back = np.zeros((n, k), dtype=np.int32)
    for t in range(1, n):
        best_prev = int(np.argmax(score))
        stay = score
        switch = score[best_prev] - switch_penalty
        back[t] = np.where(stay >= switch, np.arange(k), best_prev)
        score = np.maximum(stay, switch) + log_emit[t]
    path = np.zeros(n, dtype=np.int32)
    path[-1] = int(np.argmax(score))
    for t in range(n - 1, 0, -1):
        path[t - 1] = back[t, path[t]]
    return path


def segments(x, switch_penalty=8.0, min_score=MIN_SCORE):
    """[(start s, end s, chord)] for a recording, adjacent equal chords merged."""
    log_emit, times = emissions(x, min_score)
    if len(times) == 0:
        return []
    path = viterbi(log_emit, switch_penalty)
    out = []
    end_of = lambda i: times[i] + HOP / RATE
    for i, state in enumerate(path):
        name = STATES[state]
        if out and out[-1][2] == name:
            out[-1] = (out[-1][0], end_of(i), name)
        else:
            out.append((times[i], end_of(i), name))
    return [(round(float(a), 2), round(float(b), 2), c) for a, b, c in out]
