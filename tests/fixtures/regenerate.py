"""Rebuild the committed 16 kHz speech fixtures from Piper. Run by hand only.

    .venv/bin/python tests/fixtures/regenerate.py            # overwrite tests/fixtures/*.wav
    .venv/bin/python tests/fixtures/regenerate.py --out DIR  # write into DIR instead

Each phrase is spoken by the running ``wyoming-piper`` service through
``helpers.wyoming_client.synthesize`` and converted with
``helpers.audio.resample_to_16k_mono``. The Piper host and port come from
``WYOMING_HOST`` and ``PIPER_PORT`` in ``${HOME_AI_DATA:-~/home-ai}/.env``
(shell exports override the file). Home Assistant is not involved.
"""

import argparse
import sys
from pathlib import Path

FIXTURES_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(FIXTURES_DIR.parent))

from helpers.audio import read_wav, resample_to_16k_mono
from helpers.env import load_env, require
from helpers.wyoming_client import synthesize

PHRASES = {
    "what-time-is-it.wav": "what time is it",
    "kitchen-light.wav": "turn on the kitchen light",
    "capital-of-france.wav": "what is the capital of France",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out",
        type=Path,
        default=FIXTURES_DIR,
        help="directory to write the WAV files into (default: tests/fixtures)",
    )
    args = parser.parse_args(argv)

    env = load_env()
    host = require(env, "WYOMING_HOST")
    port = int(require(env, "PIPER_PORT"))
    args.out.mkdir(parents=True, exist_ok=True)

    for name, text in PHRASES.items():
        wav = resample_to_16k_mono(synthesize(host, port, text))
        path = args.out / name
        path.write_bytes(wav)
        rate, channels, width, pcm = read_wav(wav)
        print(
            f"{path}: {text!r} rate={rate} channels={channels} width={width} "
            f"seconds={len(pcm) / (rate * channels * width):.3f} bytes={len(wav)}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
