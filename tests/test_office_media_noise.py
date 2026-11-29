"""The office-media Pi's noise tools, ``pi/office-media/noise/``.

``noise_analyze.py`` is checked against synthesized recordings with known hum
and buzz levels; ``noise-record`` against a fake ``pw-record`` on PATH.
"""

import os
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

NOISE = Path(__file__).resolve().parent.parent / "pi" / "office-media" / "noise"
ANALYZE = NOISE / "noise_analyze.py"
RECORD = NOISE / "noise-record"
RATE = 48000

sys.path.insert(0, str(NOISE))
import noise_analyze


def sine(hz, dbfs, seconds=3.0):
    t = np.arange(int(RATE * seconds)) / RATE
    return 10 ** (dbfs / 20) * np.sqrt(2) * np.sin(2 * np.pi * hz * t)


def write_wav(path, x, channels=1, width=4):
    pcm = np.round(np.clip(x, -1, 1 - 2**-31) * 2**31).astype("<i4")
    if width == 2:
        pcm = (pcm >> 16).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(RATE)
        w.writeframes(np.repeat(pcm, channels).tobytes())


def test_hum_reads_the_level_of_60_hz_and_its_harmonics():
    r = noise_analyze.analyze(sine(60, -40) + sine(180, -50), RATE)
    assert r["hum"] == pytest.approx(-39.6, abs=0.3)  # -40 and -50 dBFS summed
    assert r["strongest"][0] == (60, pytest.approx(-40, abs=0.3))
    assert r["strongest"][1] == (180, pytest.approx(-50, abs=0.3))
    assert r["buzz"] < -100


def test_buzz_reads_1_to_10_khz_outside_the_harmonics():
    r = noise_analyze.analyze(sine(1530, -60), RATE)  # between the 25th and 26th harmonic
    assert r["buzz"] == pytest.approx(-60, abs=0.3)
    assert r["hum"] < -100
    assert r["bands"][(1000, 4000)] == pytest.approx(-60, abs=0.3)
    assert r["rms"] == pytest.approx(-60, abs=0.1)


def test_summary_skips_the_first_half_second():
    x = sine(1530, -60)
    x[: RATE // 2] = 0.5  # loud start, as if the stream opened with a click
    assert noise_analyze.analyze(x, RATE)["rms"] == pytest.approx(-60, abs=0.1)


def test_too_short_a_recording_is_refused():
    with pytest.raises(ValueError, match="at least 1 s"):
        noise_analyze.analyze(sine(60, -40, seconds=1.2), RATE)


def test_timeline_gives_each_second():
    x = np.concatenate([sine(60, -40, 1), sine(60, -60, 1)])
    rows = noise_analyze.timeline(x, RATE)
    assert [r[0] for r in rows] == [0, 1]
    assert rows[0][2] == pytest.approx(-40, abs=0.5)
    assert rows[1][2] == pytest.approx(-60, abs=0.5)


def test_cli_reads_the_first_channel_of_a_stereo_file(tmp_path):
    path = tmp_path / "wet.wav"
    write_wav(path, sine(60, -40), channels=2)
    out = subprocess.run([sys.executable, str(ANALYZE), str(path)], capture_output=True, text=True, check=True).stdout
    assert "hum -40.0" in out
    assert "60Hz -40" in out


def test_cli_refuses_16_bit_files(tmp_path):
    path = tmp_path / "s16.wav"
    write_wav(path, sine(60, -40), width=2)
    run = subprocess.run([sys.executable, str(ANALYZE), str(path)], capture_output=True, text=True, check=False)
    assert run.returncode != 0
    assert "expected 32-bit" in run.stderr


def test_noise_record_records_both_sides_and_analyzes_them(tmp_path):
    """A fake pw-record writes a WAV and waits to be stopped, like the real one under timeout."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    fake = bin_dir / "pw-record"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import sys, time, wave\n"
        "import numpy as np\n"
        f"open({str(calls)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        "ch = 2 if '--channels=2' in sys.argv else 1\n"
        f"t = np.arange({RATE} * 2) / {RATE}\n"
        "x = (0.01 * np.sqrt(2) * np.sin(2 * np.pi * 60 * t) * 2**31).astype('<i4')\n"
        "with wave.open(sys.argv[-1], 'wb') as w:\n"
        f"    w.setnchannels(ch); w.setsampwidth(4); w.setframerate({RATE})\n"
        "    w.writeframes(np.repeat(x, ch).tobytes())\n"
        "time.sleep(60)\n"
    )
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "NOISE_DIR": str(tmp_path / "rec")}
    run = subprocess.run(["bash", str(RECORD), "probe", "2"], capture_output=True, text=True, env=env, timeout=30, check=False)
    assert run.returncode == 0, run.stderr
    assert (tmp_path / "rec" / "probe-dry.wav").exists()
    assert (tmp_path / "rec" / "probe-wet.wav").exists()
    lines = calls.read_text().splitlines()
    assert any("--target=alsa_input.usb-Apogee_Electronics_JAM_96k-00.mono-fallback" in line for line in lines)
    assert any("stream.capture.sink=true" in line and "SMSL" in line for line in lines)
    assert run.stdout.count("hum -40.0") == 2


def test_noise_record_needs_a_label():
    run = subprocess.run(["bash", str(RECORD)], capture_output=True, text=True, check=False)
    assert run.returncode != 0
    assert "usage" in run.stderr
