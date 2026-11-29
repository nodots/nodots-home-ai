#!/usr/bin/env python3
"""Measure hum and buzz in WAV recordings from the office-media Pi.

    noise_analyze.py FILE.wav...             one summary per file
    noise_analyze.py --timeline FILE.wav     levels for each second of the first channel

Reads 32-bit integer PCM (what ``pw-record --format=s32`` writes) and analyses
the first channel. The summary skips the first 0.5 s, where pw-record can
write silence while the stream starts.

Levels are dBFS. "hum" is the power within 2.5 Hz of 60 Hz and its harmonics up
to 2340 Hz; "buzz" is the power from 1 kHz to 10 kHz outside those harmonics.
"""

import argparse
import sys
import wave

import numpy as np

MAINS_HZ = 60
HARMONICS = 39
HARMONIC_HALF_WIDTH_HZ = 2.5
BANDS = ((0, 50), (50, 200), (200, 1000), (1000, 4000), (4000, 10000), (10000, 24000))
SKIP_S = 0.5


def load(path):
    """First channel of a 32-bit PCM WAV as floats in [-1, 1], and its sample rate."""
    with wave.open(path) as w:
        if w.getsampwidth() != 4:
            raise ValueError(f"{path}: {8 * w.getsampwidth()}-bit samples, expected 32-bit (pw-record --format=s32)")
        channels = w.getnchannels()
        rate = w.getframerate()
        frames = w.readframes(w.getnframes())
    x = np.frombuffer(frames, dtype="<i4").astype(np.float64) / 2**31
    return x.reshape(-1, channels)[:, 0], rate


def db(power):
    return float(10 * np.log10(power + 1e-30))


def spectrum(x, rate):
    """Frequencies and one-sided power per bin, scaled so a full-scale sine reads -3 dBFS in total."""
    window = np.hanning(len(x))
    power = np.abs(np.fft.rfft(x * window)) ** 2 / (window**2).sum() / len(x) * 2
    return np.fft.rfftfreq(len(x), 1 / rate), power


def harmonic_mask(freqs):
    mask = np.zeros_like(freqs, dtype=bool)
    for k in range(1, HARMONICS + 1):
        mask |= np.abs(freqs - MAINS_HZ * k) < HARMONIC_HALF_WIDTH_HZ
    return mask


def analyze(x, rate):
    """Summary levels in dBFS: rms, hum, buzz, the strongest harmonics, and BANDS."""
    x = x[int(rate * SKIP_S):]
    if len(x) < rate:
        raise ValueError(f"{len(x)} samples after skipping {SKIP_S} s; need at least 1 s")
    freqs, power = spectrum(x, rate)
    mask = harmonic_mask(freqs)
    harmonics = {
        MAINS_HZ * k: db(power[np.abs(freqs - MAINS_HZ * k) < HARMONIC_HALF_WIDTH_HZ].sum())
        for k in range(1, HARMONICS + 1)
    }
    return {
        "rms": db(np.mean(x**2)),
        "hum": db(power[mask].sum()),
        "buzz": db(power[(freqs > 1000) & (freqs < 10000) & ~mask].sum()),
        "strongest": sorted(harmonics.items(), key=lambda kv: kv[1], reverse=True)[:6],
        "bands": {(lo, hi): db(power[(freqs >= lo) & (freqs < hi)].sum()) for lo, hi in BANDS},
    }


def timeline(x, rate):
    """(second, rms, hum, buzz) in dBFS for each whole second."""
    rows = []
    for i in range(len(x) // rate):
        part = x[i * rate:(i + 1) * rate]
        freqs, power = spectrum(part, rate)
        mask = harmonic_mask(freqs)
        rows.append((
            i,
            db(np.mean(part**2)),
            db(power[mask].sum()),
            db(power[(freqs > 1000) & (freqs < 10000) & ~mask].sum()),
        ))
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--timeline", action="store_true", help="levels for each second")
    parser.add_argument("files", nargs="+")
    args = parser.parse_args(argv)
    for path in args.files:
        x, rate = load(path)
        if args.timeline:
            for second, rms, hum, buzz in timeline(x, rate):
                print(f"{path}: t={second:3d}s rms {rms:6.1f}  hum {hum:6.1f}  buzz {buzz:6.1f}")
            continue
        r = analyze(x, rate)
        print(f"{path}: rms {r['rms']:.1f} dBFS | hum {r['hum']:.1f} | buzz 1-10k {r['buzz']:.1f}")
        print("   strongest: " + ", ".join(f"{hz}Hz {level:.0f}" for hz, level in r["strongest"]))
        print("   bands: " + ", ".join(f"{lo}-{hi} {level:.0f}" for (lo, hi), level in r["bands"].items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
