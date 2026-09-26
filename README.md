# Home AI Server

A local Home Assistant + Wyoming Whisper + Wyoming Piper + Ollama voice stack for development. This gives you a local speech-to-text → Home Assistant intent → text-to-speech pipeline, plus a local LLM server for later integration.

## Quick start

1. `make init`, which creates `~/home-ai` and `~/home-ai/.env` with the real path.
2. `make venv`.
3. `make up`. The first run pulls images. Image downloads can stall on some networks; `make pull` can be re-run on its own, and completed layers are kept.
4. Onboard Home Assistant at http://localhost:8123. The root page redirects to `/onboarding.html` until onboarding is done.
5. Create a long-lived access token (Profile, Security, Long-lived access tokens). Put it in `~/home-ai/.env` as `HA_TOKEN=`. Never commit it.
6. Run `.venv/bin/python scripts/ha_add_wyoming.py`, which registers Whisper (:10300) and Piper (:10200) in HA.
7. Run `.venv/bin/python scripts/ha_create_pipeline.py`, which creates and prefers the `Local` Assist pipeline.
8. Run `scripts/ollama_pull.sh`, which pulls `OLLAMA_MODEL` (qwen3:8b, about 5 GB).
9. `make test`, then `make gate`.

All scripts are idempotent.

## Prerequisites

- Docker Engine (not Docker Desktop) with Compose v2, and your user in the `docker` group
- Python 3.12 with `venv`
- At least 25 GB free disk: about 15.7 GB of images and the 5.2 GB qwen3:8b model, plus headroom for Home Assistant data and the Whisper and Piper models.
- A browser for Home Assistant onboarding
- No GPU is required. The stack runs CPU-only.

## Layout

The repository lives at `~/Code/nodots-home-ai/`. The data root lives beside it at `~/home-ai/`, containing configuration and model data that persists across container restarts:

```text
~/home-ai/
├── .env
├── homeassistant/
├── whisper/
├── piper/
└── ollama/
```

The `.env` file is never committed and is created by `make init` with the real absolute path to `HOME_AI_DATA`.

## Scripts

### `ha_add_wyoming.py`

Registers Whisper (:10300) and Piper (:10200) in Home Assistant through the config-flow API. Idempotent: if a Wyoming config entry already has a given host and port, it is left unchanged.

Flags:
- `--url` (optional): Home Assistant base URL, overriding `HA_URL` from `.env`
- `--token` (optional): long-lived access token, overriding `HA_TOKEN` from `.env`

Note: This script reads host and port from HA's storage file under `HOME_AI_DATA`, because HA 2026.9.3's API does not expose them. The `--url` argument must point to the HA whose data is under `HOME_AI_DATA`.

### `ha_create_pipeline.py`

Creates the `Local` Assist pipeline (Wyoming STT → HA agent → Wyoming TTS) and sets it as preferred. Idempotent: if a `Local` pipeline already exists it is reused (and updated in place if its fields differ); if several exist the script exits with an error.

Flags:
- `--url` (optional): Home Assistant base URL, overriding `HA_URL` from `.env`
- `--token` (optional): long-lived access token, overriding `HA_TOKEN` from `.env`

Note: This script selects only STT/TTS entities of the `wyoming` platform. It ignores others, such as `tts.google_translate_en_com`, which onboarding may add.

### `ollama_pull.sh`

Pulls `OLLAMA_MODEL` into the running `ollama` container, only if it is absent. Idempotent: reads from the environment when set and non-empty, otherwise from `${HOME_AI_DATA:-$HOME/home-ai}/.env`. Prints `already present: <model>` or `pulled: <model>` to stdout.

## Tests and CI

Run tests with `make test` (everything except gates) and `make gate` (gates only). Both accept `PYTEST_ARGS` to pass extra pytest arguments: `make test PYTEST_ARGS="-k audio"`.

Test markers:
- `stack`: needs the running stack; never skipped, fails without it
- `gate`: restarts the stack; run only via `make gate`, alone in its wave

Any skipped test fails the session. CI runs `ruff check .` and `pytest -m "not stack and not gate"` on every PR and every push to `main`.

Gates restart the stack. Never run `make down` or a gate while something else uses the stack. The three gates are:
- **V0**: the stack comes up, answers, restarts cleanly.
- **V1**: speech in, HA answers, speech out, over the WebSocket API, with three refusal checks.
- **V2**: the Ollama model persists across restart.

Running `make gate` takes about a minute and restarts the stack three times, once per gate; the V3 walkthrough measured 54.65 s. pytest prints no output for a gate until that gate finishes, which can make the run appear stalled for about 20 s at a time. Use `make gate PYTEST_ARGS="-s"` to see each gate's phase log live.

## Corrections to the setup doc

The frozen document `docs/home-ai-server-setup.md` describes the original manual setup. These differences apply here:

- HA reaches Whisper and Piper at `127.0.0.1`, not the LAN IP, because HA runs in host network mode.
- Data lives in `~/home-ai`, set by `HOME_AI_DATA`, not beside `compose.yaml`.
- `TZ`, `WHISPER_MODEL` and `PIPER_VOICE` come from `.env`.
- The `Local` pipeline's TTS language is `en_US`, because Piper lists voices only under `en_US`.
- HA 2026.9.3's pipeline API returns spoken replies as MP3 only. The V1 gate decodes them with the HA container's own `ffmpeg`.

## Known limitations

- `tiny-int8` Whisper transcribes Piper's replies poorly; "7:42 PM" came back as "740 2PM". Move to a larger model as the doc's section 10 suggests.
- The time question returns `action_done`, not `query_answer`, on HA 2026.9.3.
- Every test run prints a `DeprecationWarning` for `audioop` from the `wyoming` package (1.10.2, `wyoming/audio.py:12`), and the warning is harmless. The `wyoming` package imports `audioop` inside a `try` and falls back to its bundled `pyaudioop` when the import fails (`wyoming/audio.py:10-14`), so Python 3.13, which removes `audioop`, does not break it.

## Next: the router

Once the base pipeline works, add a custom router:

- request classification
- model selection
- fallback behavior
- tool access
- conversation context
- response normalization

The router is out of scope for this repository's first program and will be planned separately.
