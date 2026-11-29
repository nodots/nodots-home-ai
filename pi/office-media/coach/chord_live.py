#!/usr/bin/env python3
"""The chord being played now, from raw 32-bit float mono samples at 48 kHz on stdin.

    pw-record --target=<JAM node> --rate=48000 --channels=1 --format=f32 --raw - | chord_live.py

Prints a line each time the chord changes: elapsed seconds, chord, match score.
A chord must win STABLE frames in a row (100 ms each) before it is printed.
"""

import argparse
import sys
import time

import chords
import numpy as np


def stable_changes(classified, stable=3):
    """Yield (frame index, chord, score) when a chord has won `stable` frames in a row and differs from the last one."""
    current, run_name, run_len = None, None, 0
    for i, (name, score) in enumerate(classified):
        run_len = run_len + 1 if name == run_name else 1
        run_name = name
        if run_len == stable and name != current:
            current = name
            yield i, name, score


def read_frames(stream):
    """Successive chords.FRAME-sample frames, chords.HOP apart, from raw float32 samples."""
    buf = np.zeros(0, dtype=np.float32)
    need = chords.HOP * 4
    while True:
        data = stream.read(need)
        if not data:
            return
        buf = np.concatenate([buf, np.frombuffer(data[: len(data) // 4 * 4], dtype="<f4")])
        while len(buf) >= chords.FRAME:
            yield buf[: chords.FRAME].astype(np.float64)
            buf = buf[chords.HOP:]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--stable", type=int, default=3, help="frames in a row before a chord is printed")
    args = parser.parse_args(argv)
    t0 = time.monotonic()
    classified = (chords.classify(f) for f in read_frames(sys.stdin.buffer))
    for _, name, score in stable_changes(classified, args.stable):
        print(f"{time.monotonic() - t0:7.1f}s  {name:4s}  {score:.2f}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
