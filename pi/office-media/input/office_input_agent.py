#!/usr/bin/env python3
"""Instrument input agent for the office-media Pi.

Meters the JAM and both Scarlett 2i2 inputs, and sets the gains of the
``office_instrument_in`` mixer (filter-chain) in front of Guitarix:

- The input being played reaches Guitarix; the others are muted. The JAM wins
  whenever it is played, because the mics also hear the speakers playing it.
  The mics take over only after the JAM has been idle for ``HOLD_S`` and while
  no other stream (AirPlay, Sendspin) plays into ``office_limiter``: the mics
  would feed that music back through Guitarix.
- The selected input's gain moves toward a peak of ``TARGET_DB`` at Guitarix's
  input, within ``MAX_CUT_DB``..``MAX_BOOST_DB``; it falls faster than it
  rises, and holds through silence.
- ``office_limiter``'s volume is held at 1.0. A lower value attenuates every
  office source before the limiter (2026-12-08: 0.30, set by Sendspin).

Speaker level stays capped by ``office_limiter`` (-25 dBFS true peak).
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass

import numpy as np

JAM_SOURCE = "alsa_input.usb-Apogee_Electronics_JAM_96k-00.mono-fallback"
SCARLETT_SOURCE = "alsa_input.usb-Focusrite_Scarlett_2i2_USB-00.analog-stereo"
MIXER = "office_instrument_in"
LIMITER = "office_limiter"
# Music trim sink (limiter/office-music.conf): Sendspin and AirPlay play into it,
# and its output stream feeds LIMITER whether or not music is playing.
MUSIC = "office_music"
SMSL_SINK = "alsa_output.usb-SMSL_SMSL_USB_AUDIO-00.analog-stereo"

RATE = 48000
BLOCK_S = 0.1
FLOOR_DB = -120.0

# Playing thresholds, block peaks in dBFS. Measured floors: JAM with a guitar
# at full volume and muted strings -71..-77 (2026-11-28); idle Scarlett mics
# -54..-70 (2026-12-08); at agent start, with no playing asked for, the mics read -38 and switched (2026-12-08).
JAM_ON_DB = -50.0
MIC_ON_DB = -30.0
HOLD_S = 10.0

TARGET_DB = -12.0
MAX_BOOST_DB = 12.0
MAX_CUT_DB = -12.0
UP_DB_PER_S = 1.0
DOWN_DB_PER_S = 10.0
WINDOW_S = 3.0

# Two mics on one guitar sum at Guitarix's input: each gets half.
MIC_SHARE = 0.5


@dataclass(frozen=True)
class Gains:
    jam: float
    mic1: float
    mic2: float


class _Gain:
    """Gain toward TARGET_DB from the highest peak of the last WINDOW_S."""

    def __init__(self) -> None:
        self.db = 0.0
        self._peaks: deque[tuple[float, float]] = deque()
        self._last_t: float | None = None

    def adapt(self, t: float, peak_db: float) -> None:
        dt = BLOCK_S if self._last_t is None else max(0.0, min(t - self._last_t, 1.0))
        self._last_t = t
        self._peaks.append((t, peak_db))
        while self._peaks and self._peaks[0][0] <= t - WINDOW_S:
            self._peaks.popleft()
        loudest = max(p for _, p in self._peaks)
        want = min(MAX_BOOST_DB, max(MAX_CUT_DB, TARGET_DB - loudest))
        step = want - self.db
        self.db += min(UP_DB_PER_S * dt, max(-DOWN_DB_PER_S * dt, step))
        self.db = min(MAX_BOOST_DB, max(MAX_CUT_DB, self.db))

    def pause(self) -> None:
        self._last_t = None

    @property
    def linear(self) -> float:
        return 10 ** (self.db / 20)


class Selector:
    def __init__(self) -> None:
        self.selected = "jam"
        self._last_jam: float | None = None
        self._jam = _Gain()
        self._mics = _Gain()

    def update(self, t: float, jam_db: float, mic1_db: float, mic2_db: float, other: bool) -> Gains:
        jam_on = jam_db > JAM_ON_DB
        mic_db = max(mic1_db, mic2_db)
        mic_on = mic_db > MIC_ON_DB

        if jam_on:
            self._last_jam = t
            self.selected = "jam"
        elif self.selected == "mics" and other:
            self.selected = "jam"
        elif mic_on and not other and (self._last_jam is None or t - self._last_jam >= HOLD_S):
            self.selected = "mics"

        if self.selected == "jam" and jam_on:
            self._jam.adapt(t, jam_db)
        else:
            self._jam.pause()
        if self.selected == "mics" and mic_on:
            self._mics.adapt(t, mic_db)
        else:
            self._mics.pause()

        if self.selected == "jam":
            return Gains(jam=self._jam.linear, mic1=0.0, mic2=0.0)
        mic = self._mics.linear * MIC_SHARE
        return Gains(jam=0.0, mic1=mic, mic2=mic)


def peak_db(samples: np.ndarray) -> float:
    if samples.size == 0:
        return FLOOR_DB
    peak = int(np.max(np.abs(samples.astype(np.int32))))
    if peak == 0:
        return FLOOR_DB
    return 20 * math.log10(peak / 32768)


def _nodes(dump: list[dict]) -> dict[int, dict]:
    return {o["id"]: o for o in dump if o.get("type") == "PipeWire:Interface:Node"}


def node_id(dump: list[dict], name: str) -> int | None:
    for oid, o in _nodes(dump).items():
        if ((o.get("info") or {}).get("props") or {}).get("node.name") == name:
            return oid
    return None


def other_playback(dump: list[dict]) -> bool:
    """True when a running playback stream feeds office_limiter or office_music.

    office_music's own output stream into the limiter is not playback.
    """
    nodes = _nodes(dump)
    sinks = {i for i in (node_id(dump, LIMITER), node_id(dump, MUSIC)) if i is not None}
    if not sinks:
        return False
    for o in dump:
        if o.get("type") != "PipeWire:Interface:Link":
            continue
        info = o.get("info") or {}
        if info.get("input-node-id") not in sinks:
            continue
        src = nodes.get(info.get("output-node-id"))
        if src is None:
            continue
        sinfo = src.get("info") or {}
        props = sinfo.get("props") or {}
        if props.get("node.name") == f"{MUSIC}.output":
            continue
        if props.get("media.class") == "Stream/Output/Audio" and sinfo.get("state") == "running":
            return True
    return False


def missing_limiter_links(dump: list[dict]) -> list[tuple[str, str]]:
    """Port pairs to link when office_limiter.output is not linked to the SMSL.

    WirePlumber relinks the lingering limiter output after a profile switch, but
    not after the SMSL is unplugged and plugged into another USB port
    (2026-12-11): the sink came back and the speakers stayed silent.
    """
    out_node = node_id(dump, f"{LIMITER}.output")
    smsl = node_id(dump, SMSL_SINK)
    if out_node is None or smsl is None:
        return []
    links = [o for o in dump if o.get("type") == "PipeWire:Interface:Link"
             and (o.get("info") or {}).get("output-node-id") == out_node
             and (o.get("info") or {}).get("input-node-id") == smsl]
    if len(links) >= 2:
        return []
    return [(f"{LIMITER}.output:output_{ch}", f"{SMSL_SINK}:playback_{ch}") for ch in ("FL", "FR")]


def link_command(pair: tuple[str, str]) -> list[str]:
    return ["pw-link", pair[0], pair[1]]


def relink_limiter(dump: list[dict]) -> None:
    for pair in missing_limiter_links(dump):
        result = subprocess.run(link_command(pair), capture_output=True, text=True, check=False)
        if result.returncode == 0:
            log(f"linked {pair[0]} -> {pair[1]}")
        elif "File exists" not in result.stderr:
            log(f"{pair[0]} -> {pair[1]} not linked: {result.stderr.strip()}")


def parse_volume(text: str) -> float:
    match = re.search(r"Volume:\s*([0-9.]+)", text)
    if not match:
        raise ValueError(f"no volume in wpctl output: {text!r}")
    return float(match.group(1))


def gains_differ(a: Gains, b: Gains, tolerance_db: float = 0.25) -> bool:
    """True when an input is switched on or off, or moved by more than tolerance_db."""
    for x, y in ((a.jam, b.jam), (a.mic1, b.mic1), (a.mic2, b.mic2)):
        if (x == 0.0) != (y == 0.0):
            return True
        if x and abs(20 * math.log10(x / y)) > tolerance_db:
            return True
    return False


def mixer_command(gains: Gains) -> list[str]:
    params = f'"mix:Gain 1" {gains.jam:.6f} "mix:Gain 2" {gains.mic1:.6f} "mix:Gain 3" {gains.mic2:.6f}'
    return ["pw-cli", "set-param", MIXER, "Props", f"{{ params = [ {params} ] }}"]


def meter_command(target: str, channels: int) -> list[str]:
    # Without dont-fallback, a missing source would be replaced by the default one.
    return ["pw-record", f"--target={target}", f"--rate={RATE}", f"--channels={channels}",
            "--format=s16", "--raw", "-P", "{ node.dont-fallback = true node.name = office_input_meter }", "-"]


class Meter:
    """Keeps the highest block peak per channel since the last take()."""

    def __init__(self, target: str, channels: int) -> None:
        self.target = target
        self.channels = channels
        self._lock = threading.Lock()
        self._peaks = [FLOOR_DB] * channels
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        frame_bytes = 2 * self.channels
        block = int(RATE * BLOCK_S) * frame_bytes
        while True:
            proc = subprocess.Popen(meter_command(self.target, self.channels), stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
            assert proc.stdout is not None
            while True:
                data = proc.stdout.read(block)
                if not data or len(data) % frame_bytes:
                    break
                frames = np.frombuffer(data, dtype=np.int16).reshape(-1, self.channels)
                with self._lock:
                    for c in range(self.channels):
                        self._peaks[c] = max(self._peaks[c], peak_db(frames[:, c]))
            proc.kill()
            proc.wait()
            log(f"meter {self.target} stopped (exit {proc.returncode}); retrying in 5 s")
            time.sleep(5)

    def take(self) -> list[float]:
        with self._lock:
            peaks, self._peaks = self._peaks, [FLOOR_DB] * self.channels
        return peaks


def log(message: str) -> None:
    print(f"office-input-agent: {message}", flush=True)


def pw_dump() -> list[dict]:
    return json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True, check=True).stdout)


def hold_limiter_volume(dump: list[dict]) -> None:
    limiter = node_id(dump, LIMITER)
    if limiter is None:
        return
    out = subprocess.run(["wpctl", "get-volume", str(limiter)], capture_output=True, text=True, check=True).stdout
    volume = parse_volume(out)
    if abs(volume - 1.0) > 0.005:
        log(f"{LIMITER} volume was {volume:.2f}; setting 1.00")
        subprocess.run(["wpctl", "set-volume", str(limiter), "1.0"], check=True)


def main() -> int:
    jam = Meter(JAM_SOURCE, 1)
    scarlett = Meter(SCARLETT_SOURCE, 2)
    selector = Selector()
    applied: Gains | None = None
    other = False
    next_dump = 0.0
    log("started")
    while True:
        time.sleep(BLOCK_S)
        now = time.monotonic()
        if now >= next_dump:
            next_dump = now + 2.0
            try:
                dump = pw_dump()
                other = other_playback(dump)
                hold_limiter_volume(dump)
                relink_limiter(dump)
            except (subprocess.CalledProcessError, ValueError, json.JSONDecodeError) as err:
                log(f"PipeWire state not read: {err}")
        (jam_db,) = jam.take()
        mic1_db, mic2_db = scarlett.take()
        before = selector.selected
        gains = selector.update(now, jam_db, mic1_db, mic2_db, other)
        if selector.selected != before:
            log(f"input {before} -> {selector.selected} (jam {jam_db:.1f}, mics {mic1_db:.1f}/{mic2_db:.1f} dBFS,"
                f" other playback {other})")
        if applied is None or gains_differ(gains, applied):
            result = subprocess.run(mixer_command(gains), capture_output=True, text=True, check=False)
            if result.returncode == 0:
                applied = gains
            else:
                log(f"{MIXER} gains not set: {result.stderr.strip()}")


if __name__ == "__main__":
    sys.exit(main())
