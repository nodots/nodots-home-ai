# Speech fixtures

| File | Phrase | Format |
| --- | --- | --- |
| `what-time-is-it.wav` | "what time is it" | 16 000 Hz, mono, 16-bit PCM WAV |
| `kitchen-light.wav` | "turn on the kitchen light" | 16 000 Hz, mono, 16-bit PCM WAV |
| `capital-of-france.wav` | "what is the capital of France" | 16 000 Hz, mono, 16-bit PCM WAV |

## Origin

- Spoken by the `wyoming-piper` container (image `rhasspy/wyoming-piper`),
  voice `en_US-lessac-medium` (`PIPER_VOICE`), native output 22 050 Hz mono
  16-bit.
- Requested directly over the Wyoming protocol by
  `helpers.wyoming_client.synthesize`, then converted to 16 kHz mono 16-bit by
  `helpers.audio.resample_to_16k_mono`. Home Assistant is not involved.
- The Whisper model in the stack when they were generated was `tiny-int8`
  (`WHISPER_MODEL`); it is not used to produce the files.
- Generated 2026-09-25 (capital-of-france.wav added 2026-09-25).

## Regeneration

By hand only; no test or CI job rewrites these files.

```
.venv/bin/python tests/fixtures/regenerate.py            # overwrite the committed files
.venv/bin/python tests/fixtures/regenerate.py --out DIR  # write into DIR, leave these alone
```

The stack must be running (`make up`). Host and port come from `WYOMING_HOST`
and `PIPER_PORT` in `${HOME_AI_DATA:-~/home-ai}/.env`. Piper output is not
guaranteed byte-identical across runs or image versions; the headers are.
Update the date above when the committed files are replaced.
