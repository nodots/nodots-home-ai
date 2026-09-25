# HANDOFF: H0.2 — Compose stack, env contract and data root

Branch `feat/h0-2-compose-stack` · package issue #3 · epic #1.

## Done

- `compose.yaml` — the four services from `docs/home-ai-server-setup.md` §2
  (doc lines 26–74). Diff against that block is exactly: the comment header
  plus `name: home-ai`, and seven `${VAR:?}` substitutions (`TZ`,
  `WHISPER_MODEL`, `PIPER_VOICE`, and `HOME_AI_DATA` in the four data binds).
  Service keys stay `homeassistant`, `whisper`, `piper`, `ollama` as in the
  doc; `container_name` values are `homeassistant`, `wyoming-whisper`,
  `wyoming-piper`, `ollama`.
- `.env.example` — every key from the issue with doc defaults. The
  `HOME_AI_DATA=` line is a placeholder that `make init` (H0.1) rewrites; the
  comment above it says so. No `~` anywhere.
- `tests/test_compose.py` — no `stack` marker; shells
  `docker compose --project-directory <repo> --file compose.yaml --env-file <tmp> config --format json`
  with `DOCKER_HOST=unix:///nonexistent` in the subprocess env, and with
  `HOME_AI_DATA`, `TZ`, `WHISPER_MODEL`, `PIPER_VOICE`, `COMPOSE_PROJECT_NAME`,
  `COMPOSE_FILE`, `COMPOSE_ENV_FILES` stripped from it so a shell value cannot
  mask a gap in the env file. `test_missing_env_fails_loudly` is parametrised
  over the four required keys.

## Evidence (all from `/tmp/h02-venv`, pytest 9.1.1, ruff 0.16.9)

- Before `.env.example` and `compose.yaml` existed: `4 failed, 3 errors in 0.09s`
  (all `FileNotFoundError: .env.example`).
- With `.env.example` only: module fixture errors on
  `open .../compose.yaml: no such file or directory`; every
  `test_missing_env_fails_loudly` case fails because stderr does not name the key.
- After `compose.yaml`: `7 passed in 0.19s` with `DOCKER_HOST=unix:///nonexistent`
  also set in the outer shell.
- `ruff check tests/test_compose.py` → `All checks passed!`;
  `ruff format --check` → `1 file already formatted`.

## Facts verified at source (Compose v5.5.0)

- `config --format json` normalises `./x` to an absolute path under the
  project directory, so "not `./`" is asserted as "starts with the temp
  `HOME_AI_DATA`" (`tests/test_compose.py::test_volumes_under_data_root`).
- Ports render as `{"target": 10300, "published": "10300", ...}` — target is
  an int, published is a string.
- A missing `${VAR:?}` exits 1 with
  `required variable VAR is missing a value` on stderr.

## Not done / not in lane

- The stack was never started. No `docker compose up`, `make up`, `make down`.
- `Makefile`, `requirements.txt`, `pytest.ini`, `tests/conftest.py` belong to
  H0.1 and are absent on this branch. Not verified here: `make test` and
  `make lint` collecting this file, because the Makefile does not exist on
  this branch. After H0.1 merges, run both; if `pytest.ini` or the ruff
  config sets a `line-length` under 88 or rules beyond the defaults, the
  test file may need a reformat.

## To resume cold

1. `python3 -m venv /tmp/h02-venv && /tmp/h02-venv/bin/pip install pytest ruff`
2. `/tmp/h02-venv/bin/pytest tests/test_compose.py -ra`
3. `/tmp/h02-venv/bin/ruff check tests/test_compose.py`

## Next

- H0.4 (CI) runs this file under `-m "not stack and not gate"`; it needs the
  `docker` CLI with the compose plugin on the runner but no daemon.
- V0 gate starts the stack with `HOME_AI_DATA` set by the Makefile and checks
  the four containers and ports.
