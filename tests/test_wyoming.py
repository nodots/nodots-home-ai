"""Wyoming Piper (TTS) and Whisper (STT) clients against the running stack.

Stack tests talk straight to the Wyoming ports; no Home Assistant, no token.
The committed fixtures are checked for format and for reproducibility via
``tests/fixtures/regenerate.py --out DIR``.
"""

import asyncio
import random
import struct
import subprocess
import sys
from pathlib import Path

import pytest
from helpers.audio import read_wav, resample_to_16k_mono, write_wav
from helpers.env import require
from helpers.wyoming_client import synthesize, transcribe
from wyoming.client import AsyncTcpClient
from wyoming.info import Describe, Info

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
FIXTURES_DIR = TESTS_DIR / "fixtures"
REGENERATE = FIXTURES_DIR / "regenerate.py"
FIXTURE_NAMES = ("what-time-is-it.wav", "kitchen-light.wav", "capital-of-france.wav")
FIXTURE_HEADER = (16_000, 1, 2)
MAX_FIXTURE_BYTES = 200 * 1024
SAMPLE_WIDTH = 2
DESCRIBE_TIMEOUT = 10.0

# What the image (rhasspy/wyoming-whisper, wyoming-faster-whisper 3.8.1) puts in
# its Describe answer: `build_info` in wyoming_faster_whisper/__main__.py:348-384
# names the program "faster-whisper" whatever --stt-library is, and names the
# model after --model verbatim (__main__.py:265-271 rewrites only
# tiny/base/small/medium-int8).
WHISPER_PROGRAM = "faster-whisper"
PARAKEET_MODEL = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"

# Quiet hiss. On 3 s of hiss tiny-int8 invented "You" and Parakeet returned ""
# (epic #55); this seeded clip is the regression input.
NOISE_SEED = 55
NOISE_SIGMA = 100
NOISE_SECONDS = 3
NOISE_RATE = 16_000


def _whisper(env) -> tuple[str, int]:
    return require(env, "WYOMING_HOST"), int(require(env, "WHISPER_PORT"))


def _piper(env) -> tuple[str, int]:
    return require(env, "WYOMING_HOST"), int(require(env, "PIPER_PORT"))


def _seconds(rate: int, channels: int, width: int, pcm: bytes) -> float:
    return len(pcm) / (rate * channels * width)


async def _describe(host: str, port: int) -> Info:
    async with AsyncTcpClient(host, port) as client:
        await client.write_event(Describe().event())
        while True:
            event = await client.read_event()
            if event is None:
                raise ConnectionError(f"{host}:{port} closed before sending info")
            if Info.is_type(event.type):
                return Info.from_event(event)


def _gaussian_noise_wav() -> bytes:
    rng = random.Random(NOISE_SEED)
    samples = [
        max(-32768, min(32767, round(rng.gauss(0, NOISE_SIGMA))))
        for _ in range(NOISE_SECONDS * NOISE_RATE)
    ]
    return write_wav(NOISE_RATE, struct.pack(f"<{len(samples)}h", *samples))


@pytest.mark.stack
def test_piper_synthesizes_nonempty_pcm(env):
    wav = synthesize(*_piper(env), "what time is it")

    rate, channels, width, pcm = read_wav(wav)
    duration = _seconds(rate, channels, width, pcm)
    print(
        f"piper what-time-is-it: rate={rate} channels={channels} width={width} seconds={duration:.3f}"
    )
    assert channels == 1
    assert width == SAMPLE_WIDTH
    assert duration > 0.5


@pytest.mark.stack
def test_whisper_roundtrip_kitchen_light(env):
    spoken = synthesize(*_piper(env), "turn on the kitchen light")
    audio = resample_to_16k_mono(spoken)

    text = transcribe(*_whisper(env), audio)

    print(f"kitchen-light transcript: {text!r}")
    lowered = text.lower()
    assert "kitchen" in lowered
    assert "light" in lowered


@pytest.mark.stack
def test_whisper_silence_returns_transcript_without_raising(env):
    silence = write_wav(16_000, bytes(16_000 * SAMPLE_WIDTH))

    text = transcribe(*_whisper(env), silence)

    print(f"silence transcript: {text!r}")
    assert isinstance(text, str)
    lowered = text.lower()
    assert "kitchen" not in lowered
    assert "time" not in lowered


@pytest.mark.stack
def test_whisper_describe_reports_parakeet(env):
    info = asyncio.run(
        asyncio.wait_for(_describe(*_whisper(env)), timeout=DESCRIBE_TIMEOUT)
    )

    programs = [program.name for program in info.asr]
    models = [model.name for program in info.asr for model in program.models]
    print(f"whisper describe: asr programs={programs} models={models}")
    assert programs == [WHISPER_PROGRAM]
    assert models == [PARAKEET_MODEL]


@pytest.mark.stack
def test_whisper_quiet_noise_transcribes_empty(env):
    noise = _gaussian_noise_wav()

    text = transcribe(*_whisper(env), noise)

    print(f"quiet noise transcript: {text!r}")
    assert text.strip() == "", f"3 s of quiet noise transcribed as {text!r}"


@pytest.mark.stack
def test_whisper_roundtrip_capital_of_france(env):
    path = FIXTURES_DIR / "capital-of-france.wav"
    audio = path.read_bytes()

    text = transcribe(*_whisper(env), audio)

    print(f"capital-of-france transcript: {text!r}")
    lowered = text.lower()
    assert "capital" in lowered
    assert "france" in lowered


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_committed_fixture_format(name):
    path = FIXTURES_DIR / name

    size = path.stat().st_size
    rate, channels, width, pcm = read_wav(path.read_bytes())

    print(f"fixture {name}: bytes={size} header={(rate, channels, width)}")
    assert (rate, channels, width) == FIXTURE_HEADER
    assert size < MAX_FIXTURE_BYTES
    assert pcm


@pytest.mark.stack
def test_regenerate_reproduces_fixture_headers(tmp_path):
    committed_before = {
        name: (FIXTURES_DIR / name).read_bytes() for name in FIXTURE_NAMES
    }

    result = subprocess.run(
        [sys.executable, str(REGENERATE), "--out", str(tmp_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    for name in FIXTURE_NAMES:
        committed = read_wav(committed_before[name])[:3]
        regenerated_path = tmp_path / name
        assert regenerated_path.is_file(), f"regenerate.py --out did not write {name}"
        regenerated = read_wav(regenerated_path.read_bytes())[:3]
        print(f"regenerated {name}: header={regenerated} committed={committed}")
        assert regenerated == committed == FIXTURE_HEADER
        assert (FIXTURES_DIR / name).read_bytes() == committed_before[name], (
            f"regenerate.py --out modified tests/fixtures/{name}"
        )
