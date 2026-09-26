# Home AI Server

A local Home Assistant + Wyoming Whisper + Wyoming Piper + Ollama voice stack for development. This gives you a local speech-to-text → Home Assistant intent → text-to-speech pipeline, plus a local LLM server for later integration. With the `Claude` pipeline, requests Home Assistant cannot answer locally go to Claude through HA's built-in Anthropic integration; see [Claude](#claude) for what that sends out of the house and what it costs.

## Quick start

1. `make init`, which creates `~/home-ai` and `~/home-ai/.env` with the real path.
2. `make venv`.
3. `make up`. The first run pulls images. Image downloads can stall on some networks; `make pull` can be re-run on its own, and completed layers are kept.
4. Onboard Home Assistant at http://localhost:8123. The root page redirects to `/onboarding.html` until onboarding is done.
5. Create a long-lived access token (Profile, Security, Long-lived access tokens). Put it in `~/home-ai/.env` as `HA_TOKEN=`. Never commit it.
6. Put your Anthropic API key in `~/home-ai/.env` as `ANTHROPIC_API_KEY=`, and make the file readable by you alone with `chmod 600 ~/home-ai/.env`. Never commit it.
7. Run `.venv/bin/python scripts/ha_add_wyoming.py`, which registers Whisper (:10300) and Piper (:10200) in HA.
8. Run `.venv/bin/python scripts/ha_add_anthropic.py`, which adds HA's Anthropic integration from the key and makes its conversation agent answer-only.
9. Run `.venv/bin/python scripts/ha_create_pipeline.py`, which creates the `Local` Assist pipeline and leaves the preferred pipeline alone.
10. Run `.venv/bin/python scripts/ha_create_pipeline.py --name Claude --agent anthropic --prefer-local-intents --set-preferred`, which creates the `Claude` pipeline and makes it the preferred one.
11. Run `scripts/ollama_pull.sh`, which pulls `OLLAMA_MODEL` (qwen3:8b, about 5 GB).
12. `make test`, then `make gate`.

All scripts are idempotent.

If you want no cloud at all, skip step 6 and step 8, run step 9 as `.venv/bin/python scripts/ha_create_pipeline.py --set-preferred` so that `Local` is preferred, and skip step 10. `make test` and `make gate` still expect the key: they run `ha_add_anthropic.py` and the `Claude` invocation themselves, fail without the key, and leave `Claude` preferred when it is present.

## Prerequisites

- Docker Engine (not Docker Desktop) with Compose v2, and your user in the `docker` group
- Python 3.12 with `venv`
- At least 25 GB free disk: about 15.7 GB of images and the 5.2 GB qwen3:8b model, plus headroom for Home Assistant data and the Whisper and Piper models.
- A browser for Home Assistant onboarding
- An Anthropic API key and internet access, for Claude and for `make test`. Neither is needed for the offline `Local` pipeline.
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

### `ha_add_anthropic.py`

Adds Home Assistant's built-in Anthropic integration from `ANTHROPIC_API_KEY` in `.env`, then configures the integration's conversation agent:

- answer-only: it has no access to Home Assistant's controls, so it cannot operate devices;
- Claude Haiku 4.5, the integration's recommended model;
- a prompt asking for one or two short sentences suited to speaking aloud, with no lists or markdown.

Idempotent: if an `anthropic` config entry already exists it is reused, and the conversation agent is rewritten only if it differs from the settings above. The key is read only from `.env` or the environment; there is no flag for it.

Flags:
- `--url` (optional): Home Assistant base URL, overriding `HA_URL` from `.env`
- `--token` (optional): long-lived access token, overriding `HA_TOKEN` from `.env`

Rotating the key is done by hand: enter the new key in HA's Anthropic integration settings, then update `ANTHROPIC_API_KEY` in `~/home-ai/.env`. The script never changes the key of an existing entry, because HA does not return it through the API.

### `ha_create_pipeline.py`

Creates or updates one Assist pipeline (Wyoming STT → conversation agent → Wyoming TTS). With no flags it creates the `Local` pipeline with HA's own agent. Idempotent on the name: if one pipeline has the name it is reused (and updated in place if its fields differ); if several have it the script exits with an error. No other pipeline is created, updated or deleted.

Flags:
- `--url` (optional): Home Assistant base URL, overriding `HA_URL` from `.env`
- `--token` (optional): long-lived access token, overriding `HA_TOKEN` from `.env`. It is visible in the process list, so prefer `.env`.
- `--name` (optional): the pipeline name, default `Local`
- `--agent home_assistant|anthropic` (optional): the conversation agent, default `home_assistant`. `anthropic` selects the single conversation agent of the Anthropic integration.
- `--prefer-local-intents` / `--no-prefer-local-intents` (optional): try HA's own intents before the agent, or not. Absent, an existing pipeline keeps its value and a new one has it off.
- `--set-preferred` (optional): make this pipeline the preferred one. Without it the preferred pipeline is left alone.

The two standard invocations are `ha_create_pipeline.py` (the `Local` pipeline) and `ha_create_pipeline.py --name Claude --agent anthropic --prefer-local-intents --set-preferred` (the `Claude` pipeline). Use these exactly; the script does not stop you from, for example, pointing `Local` at the Anthropic agent.

Note: This script selects only STT/TTS entities of the `wyoming` platform. It ignores others, such as `tts.google_translate_en_com`, which onboarding may add.

### `ollama_pull.sh`

Pulls `OLLAMA_MODEL` into the running `ollama` container, only if it is absent. Idempotent: reads from the environment when set and non-empty, otherwise from `${HOME_AI_DATA:-$HOME/home-ai}/.env`. Prints `already present: <model>` or `pulled: <model>` to stdout.

## Claude

The `Claude` pipeline is the preferred one, so it is what HA uses unless you pick another. It tries HA's own intents first, such as the time or a device command, and passes only a request that none of them matches to Claude. A device command that matches no device, such as "turn on the kitchen light" when there is no kitchen light, also reaches Claude, which can answer but cannot act. The `Local` pipeline remains fully offline, and can be selected in the Assist dialog.

### What leaves the house

Speech is transcribed by Whisper and spoken by Piper on this host; only text is sent. With the `Claude` pipeline:

1. The text of any request HA cannot answer locally is sent to Anthropic.
2. Earlier turns from the same conversation session (about 5 minutes) go with it, including ones HA answered locally, plus a system prompt that includes the current date and time.
3. HA stores the API key in plain text in its own storage under `~/home-ai/homeassistant/.storage`.

### Cost

Each spoken or typed question that Claude answers costs a fraction of a cent. `make test` needs internet access and calls Claude Haiku 4.5 a few times, a few cents per run.

## Tests and CI

Run tests with `make test` (everything except gates) and `make gate` (gates only). Both accept `PYTEST_ARGS` to pass extra pytest arguments: `make test PYTEST_ARGS="-k audio"`.

Test markers:
- `stack`: needs the running stack; never skipped, fails without it
- `gate`: restarts the stack; run only via `make gate`, alone in its wave

Any skipped test fails the session. CI runs `ruff check .` and `pytest -m "not stack and not gate"` on every PR and every push to `main`.

Gates restart the stack. Never run `make down` or a gate while something else uses the stack. The four gates are:
- **V0**: the stack comes up, answers, restarts cleanly.
- **V1**: speech in, HA answers, speech out, over the WebSocket API, with three refusal checks.
- **V2**: the Ollama model persists across restart.
- **VC**: speech through the preferred `Claude` pipeline: the time is answered locally, a general question is answered by Claude, and a device command reaches Claude and triggers no service call.

Running `make gate` restarts the stack four times, once per gate. The V3 walkthrough measured 54.65 s for V0, V1 and V2; VC alone took 40.22 s in its verification run. pytest prints no output for a gate until that gate finishes, which can make the run appear stalled for about 20 s at a time. Use `make gate PYTEST_ARGS="-s"` to see each gate's phase log live.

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
