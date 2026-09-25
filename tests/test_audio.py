"""Unit tests for the stdlib audio helpers. No stack, no fixture files."""

import io
import itertools
import math
import struct
import wave

import pytest
from helpers.audio import UnsupportedSampleWidth, read_wav, resample_to_16k_mono

SOURCE_RATE = 22_050
TONE_HZ = 440
AMPLITUDE = 16_000


def _sine_pcm(rate: int, seconds: float, hz: float) -> bytes:
    frames = int(rate * seconds)
    samples = (
        round(AMPLITUDE * math.sin(2 * math.pi * hz * n / rate)) for n in range(frames)
    )
    return struct.pack(f"<{frames}h", *samples)


def _wav(rate: int, channels: int, width: int, pcm: bytes) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(width)
        writer.setframerate(rate)
        writer.writeframes(pcm)
    return buffer.getvalue()


def test_resample_header_and_duration():
    source = _wav(SOURCE_RATE, 1, 2, _sine_pcm(SOURCE_RATE, 1.0, TONE_HZ))

    rate, channels, width, pcm = read_wav(resample_to_16k_mono(source))

    assert (rate, channels, width) == (16_000, 1, 2)
    input_seconds = 1.0
    output_seconds = len(pcm) / (width * channels * rate)
    assert abs(output_seconds - input_seconds) <= 0.02 * input_seconds


def _samples(pcm: bytes) -> tuple[int, ...]:
    return struct.unpack(f"<{len(pcm) // 2}h", pcm)


def _zero_crossings(samples: tuple[int, ...]) -> int:
    return sum(1 for a, b in itertools.pairwise(samples) if (a < 0) != (b < 0))


def test_resample_preserves_tone():
    source = _wav(SOURCE_RATE, 1, 2, _sine_pcm(SOURCE_RATE, 1.0, TONE_HZ))

    rate, _, _, pcm = read_wav(resample_to_16k_mono(source))
    one_second = _samples(pcm)[:rate]

    expected = 2 * TONE_HZ
    assert abs(_zero_crossings(one_second) - expected) <= 0.05 * expected


def test_stereo_is_averaged():
    frames = SOURCE_RATE // 10
    interleaved = struct.pack(f"<{frames * 2}h", *([1000, 3000] * frames))
    source = _wav(SOURCE_RATE, 2, 2, interleaved)

    rate, channels, width, pcm = read_wav(resample_to_16k_mono(source))

    assert (rate, channels, width) == (16_000, 1, 2)
    samples = _samples(pcm)
    assert len(samples) == round(frames * 16_000 / SOURCE_RATE)
    assert set(samples) == {2000}


@pytest.mark.parametrize("width", [1, 3, 4])
def test_non_16bit_raises(width):
    source = _wav(SOURCE_RATE, 1, width, bytes(width * 100))

    with pytest.raises(UnsupportedSampleWidth, match=f"sample width {width} bytes"):
        resample_to_16k_mono(source)
