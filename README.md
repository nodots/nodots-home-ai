# Home AI Server

A local Home Assistant + Wyoming Whisper + Wyoming Piper + Ollama voice stack for development. This gives you a local speech-to-text → Home Assistant intent → text-to-speech pipeline, plus a local LLM server for later integration.

## Quick start

`make init`
`make venv`
`make up`
`make test`

## Prerequisites

<!-- filled by H3.1 -->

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

<!-- filled by H3.1 -->

## Tests and CI

<!-- filled by H3.1 -->

## Next: the router

<!-- filled by H3.1 -->
