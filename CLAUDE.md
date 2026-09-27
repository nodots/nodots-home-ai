@.claude/worker-contract.md

# Home AI Server

This repository stands up a local Home Assistant + Wyoming Whisper + Wyoming Piper + Ollama voice stack, with Caddy as its HTTPS front end, for development.

## Stack management

`make up` is allowed and idempotent. Feature packages must never `make down`; only gates restart the shared singleton stack that all workers depend on.

## Data root and environment

The data root is `${HOME_AI_DATA:-${HOME}/home-ai}`, defaulting to `~/home-ai/` beside the repo. The environment file lives at `${HOME_AI_DATA}/.env` and is never committed. The Makefile exports `HOME_AI_DATA` so shell values override the file.

## Frozen boundaries

Everything under `docs/` is frozen input and is never edited by any package. Corrections go in `README.md` via later phases.

## Test invocation

Run tests with `make test` and `make gate`, both accepting `PYTEST_ARGS` (e.g., `make test PYTEST_ARGS="-k audio"`). Helpers are imported as `from helpers.env import load_env` (`pytest.ini` sets `pythonpath = tests`). Scripts under `scripts/` accept `--url` and `--token` flags to override `.env` values.

After each test run, report the summary line from the output.

## Hooks and settings

The scope and handoff hooks are wired by the agentic-work-packages plugin, so no `.claude/settings.json` is needed.
