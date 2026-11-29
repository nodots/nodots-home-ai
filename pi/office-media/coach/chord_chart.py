#!/usr/bin/env python3
"""Chord chart of a recording: chord_chart.py IN.wav OUT.json

Reads a 32-bit integer or float WAV at 48 kHz (what pw-record writes), mixes it
to mono, and writes [{"start": s, "end": s, "chord": name}, ...] to OUT.json.
Also prints the chart, one line per chord.
"""

import argparse
import json
import sys
import wave

import chords
import numpy as np


def load(path):
    with wave.open(path) as w:
        if w.getframerate() != chords.RATE:
            raise ValueError(f"{path}: {w.getframerate()} Hz, expected {chords.RATE}")
        if w.getsampwidth() != 4:
            raise ValueError(f"{path}: {8 * w.getsampwidth()}-bit samples, expected 32-bit (pw-record --format=s32)")
        ch = w.getnchannels()
        data = w.readframes(w.getnframes())
    x = np.frombuffer(data, dtype="<i4").astype(np.float64) / 2**31
    return x.reshape(-1, ch).mean(axis=1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("wav")
    parser.add_argument("out")
    parser.add_argument("--switch-penalty", type=float, default=8.0, help="higher: fewer, longer chords")
    parser.add_argument(
        "--min-score", type=float, default=0.45,
        help="chord match below which a frame is N; a band mix scores lower than a guitar alone",
    )
    args = parser.parse_args(argv)
    segs = chords.segments(load(args.wav), args.switch_penalty, args.min_score)
    with open(args.out, "w") as f:
        json.dump([{"start": a, "end": b, "chord": c} for a, b, c in segs], f, indent=1)
    for a, b, c in segs:
        print(f"{int(a // 60)}:{a % 60:05.2f}  {b - a:5.1f}s  {c}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
