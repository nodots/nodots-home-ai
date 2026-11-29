#!/usr/bin/env python3
"""Play-along coach for the office-media Pi.

    coach_server.py --song ~/recordings/coach/act-we-act --title "The Act We Act"

Needs SONG.wav (the track as recorded from the SMSL feed, 48 kHz, 32-bit) and
SONG.chart.json (chord_chart.py's output). Records two PipeWire streams:

- the JAM input: the chord being played (chords.classify, 3 stable frames);
- the SMSL feed: aligned against SONG.wav every second for the song position.

Serves on 127.0.0.1:PORT (default 8010):

- GET /events: Server-Sent Events, one JSON snapshot (coach.Coach.tick) every 200 ms;
- GET /state: the latest snapshot as JSON.
"""

import argparse
import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import align
import chord_chart
import chord_live
import chords
import coach
import numpy as np

JAM = "alsa_input.usb-Apogee_Electronics_JAM_96k-00.mono-fallback"
SMSL = "alsa_output.usb-SMSL_SMSL_USB_AUDIO-00.analog-stereo"
ALIGN_WINDOW_S = 6.0
ALIGN_EVERY_S = 1.0
TICK_S = 0.2


def pw_record(target, channels, monitor=False):
    cmd = ["pw-record", f"--target={target}", "--rate=48000", f"--channels={channels}", "--format=f32", "--raw"]
    if monitor:
        cmd[1:1] = ["-P", "stream.capture.sink=true"]
    return subprocess.Popen([*cmd, "-"], stdout=subprocess.PIPE)


def follow_guitar(state, stream):
    classified = (chords.classify(f) for f in chord_live.read_frames(stream))
    for _, name, _ in chord_live.stable_changes(classified):
        with state.lock:
            state.coach.set_played(name)


def follow_song(state, stream, aligner):
    keep = int(ALIGN_WINDOW_S * chords.RATE)
    buf = np.zeros(0, dtype=np.float32)
    last = 0.0
    while True:
        data = stream.read(4800 * 2 * 4)  # 100 ms of stereo float32
        if not data:
            return
        now = time.monotonic()
        stereo = np.frombuffer(data[: len(data) // 8 * 8], dtype="<f4").reshape(-1, 2)
        buf = np.concatenate([buf, stereo.mean(axis=1)])[-keep:]
        if len(buf) < keep or now - last < ALIGN_EVERY_S:
            continue
        last = now
        start, confidence = aligner.locate(align.features(buf.astype(np.float64)))
        with state.lock:
            state.confidence = round(confidence, 1)
            if start is not None:
                state.coach.offer_position(start + len(buf) / chords.RATE, now)


class State:
    def __init__(self, c):
        self.coach = c
        self.lock = threading.Lock()
        self.snapshot = {}
        self.confidence = 0.0

    def run_ticks(self):
        while True:
            with self.lock:
                snap = self.coach.tick(time.monotonic())
                snap["confidence"] = self.confidence
                self.snapshot = snap
            time.sleep(TICK_S)


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/state":
                body = json.dumps(state.snapshot).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    while True:
                        self.wfile.write(f"data: {json.dumps(state.snapshot)}\n\n".encode())
                        self.wfile.flush()
                        time.sleep(TICK_S)
                except (BrokenPipeError, ConnectionResetError):
                    return
            else:
                self.send_error(404)

    return Handler


def serve(state, port):
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--song", required=True, type=Path, help="path without extension: SONG.wav and SONG.chart.json")
    parser.add_argument("--title", required=True)
    parser.add_argument("--port", type=int, default=8010)
    args = parser.parse_args(argv)

    chart = coach.Chart(json.loads(args.song.with_suffix(".chart.json").read_text()))
    aligner = align.Aligner(align.features(chord_chart.load(str(args.song.with_suffix(".wav")))))
    state = State(coach.Coach(args.title, chart))
    serve(state, args.port)

    guitar = pw_record(JAM, 1)
    song = pw_record(SMSL, 2, monitor=True)
    threads = [
        threading.Thread(target=follow_guitar, args=(state, guitar.stdout), daemon=True),
        threading.Thread(target=follow_song, args=(state, song.stdout, aligner), daemon=True),
        threading.Thread(target=state.run_ticks, daemon=True),
    ]
    for t in threads:
        t.start()
    print(f"coach: serving {args.title} on 127.0.0.1:{args.port}", flush=True)
    while all(t.is_alive() for t in threads[:2]):
        time.sleep(1)
    print("coach: an audio stream ended", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
