"""WAV read/write and a linear-interpolation resampler, stdlib only.

Converts Piper output (22 050 Hz) to the 16 kHz mono 16-bit little-endian PCM
the Home Assistant pipeline STT stage expects. Only 16-bit input is accepted;
any other sample width raises ``UnsupportedSampleWidth`` rather than being
converted. Multi-channel input is averaged to mono.
"""

import io
import struct
import wave

TARGET_RATE = 16_000
SAMPLE_WIDTH = 2


class UnsupportedSampleWidth(ValueError):
    """Raised when WAV input is not 16-bit PCM."""


def read_wav(data: bytes) -> tuple[int, int, int, bytes]:
    """Return ``(rate, channels, sample width in bytes, raw PCM frames)``."""
    with wave.open(io.BytesIO(data), "rb") as reader:
        return (
            reader.getframerate(),
            reader.getnchannels(),
            reader.getsampwidth(),
            reader.readframes(reader.getnframes()),
        )


def write_wav(rate: int, pcm: bytes) -> bytes:
    """Wrap mono 16-bit little-endian PCM in a WAV container."""
    if len(pcm) % SAMPLE_WIDTH:
        raise ValueError(
            f"mono 16-bit PCM must have an even byte length, got {len(pcm)}"
        )
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(SAMPLE_WIDTH)
        writer.setframerate(rate)
        writer.writeframes(pcm)
    return buffer.getvalue()


def _to_mono(pcm: bytes, channels: int) -> list[int]:
    count = len(pcm) // SAMPLE_WIDTH
    samples = struct.unpack(f"<{count}h", pcm[: count * SAMPLE_WIDTH])
    if channels == 1:
        return list(samples)
    frames = count // channels
    return [
        round(sum(samples[f * channels : (f + 1) * channels]) / channels)
        for f in range(frames)
    ]


def _resample(samples: list[int], source_rate: int, target_rate: int) -> list[int]:
    if source_rate == target_rate or not samples:
        return samples
    out_count = round(len(samples) * target_rate / source_rate)
    step = source_rate / target_rate
    last = len(samples) - 1
    out = []
    for i in range(out_count):
        position = i * step
        left = min(int(position), last)
        right = min(left + 1, last)
        fraction = position - left if left < last else 0.0
        out.append(round(samples[left] + (samples[right] - samples[left]) * fraction))
    return out


def resample_to_16k_mono(wav_bytes: bytes) -> bytes:
    """Return a 16 kHz mono 16-bit WAV of ``wav_bytes``.

    Raises ``UnsupportedSampleWidth`` if the input is not 16-bit.
    """
    rate, channels, width, pcm = read_wav(wav_bytes)
    if width != SAMPLE_WIDTH:
        raise UnsupportedSampleWidth(
            f"expected 16-bit PCM (sample width {SAMPLE_WIDTH} bytes), got sample width "
            f"{width} bytes ({width * 8}-bit)"
        )
    mono = _resample(_to_mono(pcm, channels), rate, TARGET_RATE)
    return write_wav(TARGET_RATE, struct.pack(f"<{len(mono)}h", *mono))
