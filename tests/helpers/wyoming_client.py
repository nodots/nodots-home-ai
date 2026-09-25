"""Direct Wyoming clients for Whisper (speech to text) and Piper (text to speech).

Protocol, as defined by the installed ``wyoming`` package (1.10.2):

- STT: the client sends ``Transcribe`` -> ``AudioStart`` -> ``AudioChunk``* ->
  ``AudioStop``; the server answers with ``Transcript`` (``wyoming/asr.py``).
- TTS: the client sends ``Synthesize``; the server answers ``AudioStart`` ->
  ``AudioChunk``* -> ``AudioStop`` (``wyoming/tts.py``, ``wyoming/audio.py``).

No fallback: a timeout, a closed connection, a missing ``Transcript`` or an
audio format other than mono 16-bit raises. An empty or unexpected transcript
is returned as data, not treated as a failure.
"""

import asyncio
from collections.abc import Coroutine
from typing import Any

from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.client import AsyncTcpClient
from wyoming.event import Event
from wyoming.tts import Synthesize

from helpers.audio import SAMPLE_WIDTH, TARGET_RATE, read_wav, write_wav

CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 60.0
TOTAL_TIMEOUT = 120.0
CHUNK_SAMPLES = 1024


class WyomingError(RuntimeError):
    """The server closed early, answered out of protocol, or sent an unsupported format."""


def _client(host: str, port: int) -> AsyncTcpClient:
    return AsyncTcpClient(
        host, port, connect_timeout=CONNECT_TIMEOUT, read_timeout=READ_TIMEOUT
    )


async def _read(client: AsyncTcpClient, host: str, port: int, waiting_for: str) -> Event:
    event = await client.read_event()
    if event is None:
        raise WyomingError(
            f"{host}:{port} closed the connection while waiting for {waiting_for}"
        )
    return event


async def _transcribe(host: str, port: int, wav_bytes: bytes) -> str:
    rate, channels, width, pcm = read_wav(wav_bytes)
    if (rate, channels, width) != (TARGET_RATE, 1, SAMPLE_WIDTH):
        raise WyomingError(
            f"transcribe expects {TARGET_RATE} Hz mono {SAMPLE_WIDTH * 8}-bit WAV, got "
            f"{rate} Hz, {channels} channel(s), {width * 8}-bit"
        )
    async with _client(host, port) as client:
        await client.write_event(Transcribe().event())
        await client.write_event(
            AudioStart(rate=rate, width=width, channels=channels).event()
        )
        step = CHUNK_SAMPLES * width * channels
        for offset in range(0, len(pcm), step):
            chunk = AudioChunk(
                rate=rate,
                width=width,
                channels=channels,
                audio=pcm[offset : offset + step],
            )
            await client.write_event(chunk.event())
        await client.write_event(AudioStop().event())
        while True:
            event = await _read(client, host, port, "Transcript")
            if Transcript.is_type(event.type):
                return Transcript.from_event(event).text


async def _synthesize(host: str, port: int, text: str) -> bytes:
    async with _client(host, port) as client:
        await client.write_event(Synthesize(text=text).event())
        start: AudioStart | None = None
        pcm = bytearray()
        while True:
            event = await _read(client, host, port, "AudioStop")
            if AudioStart.is_type(event.type):
                start = AudioStart.from_event(event)
                if start.width != SAMPLE_WIDTH or start.channels != 1:
                    raise WyomingError(
                        f"{host}:{port} AudioStart has width={start.width} "
                        f"channels={start.channels}; only mono {SAMPLE_WIDTH * 8}-bit "
                        f"is accepted and no conversion is done"
                    )
            elif AudioChunk.is_type(event.type):
                if start is None:
                    raise WyomingError(f"{host}:{port} sent AudioChunk before AudioStart")
                chunk = AudioChunk.from_event(event)
                if (chunk.rate, chunk.width, chunk.channels) != (
                    start.rate,
                    start.width,
                    start.channels,
                ):
                    raise WyomingError(
                        f"{host}:{port} AudioChunk format rate={chunk.rate} "
                        f"width={chunk.width} channels={chunk.channels} differs from "
                        f"AudioStart rate={start.rate} width={start.width} "
                        f"channels={start.channels}"
                    )
                pcm.extend(chunk.audio)
            elif AudioStop.is_type(event.type):
                if start is None:
                    raise WyomingError(f"{host}:{port} sent AudioStop before AudioStart")
                return write_wav(start.rate, bytes(pcm))


def _run(coroutine: Coroutine[Any, Any, Any], what: str, host: str, port: int) -> Any:
    try:
        return asyncio.run(asyncio.wait_for(coroutine, timeout=TOTAL_TIMEOUT))
    except TimeoutError as error:
        raise TimeoutError(
            f"{what} against {host}:{port} timed out (connect {CONNECT_TIMEOUT}s, "
            f"per event {READ_TIMEOUT}s, total {TOTAL_TIMEOUT}s)"
        ) from error


def transcribe(host: str, port: int, wav_bytes: bytes) -> str:
    """Send a 16 kHz mono 16-bit WAV to Whisper and return the ``Transcript`` text."""
    return _run(_transcribe(host, int(port), wav_bytes), "transcribe", host, port)


def synthesize(host: str, port: int, text: str) -> bytes:
    """Ask Piper to speak ``text``; return a mono 16-bit WAV at Piper's native rate."""
    return _run(_synthesize(host, int(port), text), "synthesize", host, port)
