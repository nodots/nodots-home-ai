# Epic: Home AI server — local voice pipeline (program `H`)

> This epic is the **agentic execution plan** for standing up the local
> Home Assistant + Wyoming Whisper + Wyoming Piper + Ollama stack described in
> `docs/home-ai-server-setup.md`, and proving the speech → intent → speech path
> works end to end. Model: `agentic-work-packages` skill (v1.2.1).
>
> **Status: DRAFT v2 — not agent-ready.** Drafted 2026-09-25, adversarially
> reviewed the same day (17 findings, all folded in; see §Review record).
> Nothing dispatches until a human approves this epic and completes Step 0.
> Once filed, the GitHub epic issue is canonical and this file is its
> planning source; the file is not edited after filing.

## Context

### What exists today (verified 2026-09-25)

The repository `~/Code/nodots-home-ai` contains one file, `docs/home-ai-server-setup.md`.
It is not a git repository. There is no `compose.yaml`, no test, no CI, no
`CLAUDE.md`, no `.claude/` directory. Nothing in this epic rebuilds existing code
because there is none; every package creates the paths it names.

Host facts the packages depend on:

| Fact | Value | Consequence |
|---|---|---|
| Docker Engine / Compose | 29.1.3 / v5.5.0, user in `docker` group | Agents can run the stack unattended |
| GPU | AMD display controller only (`c4:00.0`), no NVIDIA | CPU-only; `tiny-int8` and a q4 8B model are the ceiling |
| CPU / RAM / disk | 24 threads / 58 GB / 463 GB free | `qwen3:8b` on CPU is feasible, slow (single-digit tok/s) |
| Ports 8123, 10300, 10200, 11434 | free | No conflict with the other stopped compose projects on this host |
| `~/home-ai/` | absent | Data root is created by `make init` |
| Python | 3.12.3 with `venv` + `ensurepip`; no `uv`, no `pipx` | Test harness is a stdlib venv + `requirements.txt` |
| Node | 20.20.2 (no global `WebSocket`) | Node is not used; the HA WebSocket client is Python |
| `websocat`, `ffmpeg`, `sox`, `bats` | missing | No shell-level audio or WebSocket tooling; Python owns both. No MP3 decoder exists on this host |
| `/bin/sh` | dash (Ubuntu) | Makefile recipes need `SHELL := /bin/bash` for brace expansion |
| `gh` | 2.101.0, logged in as `nodots` | Host repo can be created and issues filed with `gh` |

### Constraints discovered while planning (not visible from the setup doc)

1. **The running stack is a host-wide singleton.** `compose.yaml` fixes
   `container_name` and host ports. Two worktrees each running `docker compose up`
   would collide on names and ports. Therefore: the compose project is pinned to
   `name: home-ai`; feature packages may run `make up` (idempotent) but never
   `make down`; only gates restart the stack; and **a gate dispatches only into
   an otherwise empty wave** — no `stack`-marked package is active while a gate
   runs, because the gate's restart would kill that package's tests or an
   in-flight model pull.
2. **Data must live outside the worktree.** The setup doc mounts `./homeassistant`
   etc. relative to `compose.yaml`. Under one-worktree-per-package, that gives
   every package a different, un-onboarded Home Assistant. Therefore the data
   root is `${HOME_AI_DATA:-${HOME}/home-ai}` (matching the doc's `~/home-ai/`
   layout) and the environment file is `${HOME_AI_DATA}/.env`, passed to compose
   with `--env-file`. The Makefile exports `HOME_AI_DATA` so the shell value
   wins over the file (Compose precedence: shell > env-file). `.env` is never
   committed.
3. **Home Assistant onboarding is held for a human by decision, not by
   necessity.** HA exposes `POST /api/onboarding/users`, `POST /auth/token` and
   the WebSocket command `auth/long_lived_access_token`, so onboarding could be
   scripted. Ken owns the owner account on this host, so `H1.0` is a human
   package (Decisions log). Every package that talks to HA depends on it.
   Whisper, Piper and Ollama do not, so they proceed in parallel.
4. **HA in `network_mode: host` reaches Whisper and Piper at `127.0.0.1`.** The
   doc says "your computer's LAN IP" because the UI flow assumes a remote host.
   Config entries created by script use `127.0.0.1`; `LAN_IP` stays in `.env` for
   a future satellite.
5. **The HA Assist pipeline STT stage expects 16 kHz, 16-bit, mono PCM.** Piper's
   `en_US-lessac-medium` emits 22 050 Hz. The audio fixture is resampled once and
   committed, so gates do not depend on Piper being deterministic.
6. **Tests that need the stack or a token must fail loudly, never skip.** A
   missing `HA_TOKEN` is an error with a message naming `H1.0`, not a skip. The
   harness fails any session that reports a skip (`conftest.py` hook), on every
   machine, not only in CI. CI runs only the subset that needs neither a stack
   nor a token (`-m "not stack and not gate"`); the deselection is reported as
   *deselected*, not *skipped*.
7. **The `stack` suite is stateful against the singleton, by design.** It
   mutates one shared HA and one Ollama. Tests that assert "before the script"
   states must reset that state themselves (delete existing Wyoming entries,
   for example) so the failing-first claim is re-runnable on this host.
8. **HA's TTS proxy URL is served without authentication** (`requires_auth =
   False`, so media players can fetch it). It is not a valid negative case.
   The HA built-in agent also returns non-empty speech for an utterance it does
   not understand, so "speech non-empty" proves nothing about the intent stage;
   assertions use `response_type`.

### The gaps this epic closes

Each becomes a package roughly one-to-one. All paths are relative to the repo
root and do not exist yet.

1. **No test harness or task runner** — `Makefile`, `requirements.txt`,
   `pytest.ini`, `tests/conftest.py`, `tests/helpers/env.py` → `H0.1`
2. **No compose stack** — `compose.yaml`, `.env.example`, `tests/test_compose.py` → `H0.2`
3. **No worker contract, no `CLAUDE.md`, no `README.md`** —
   `.claude/worker-contract.md`, `CLAUDE.md`, `README.md` → `H0.3`
4. **No CI** — `.github/workflows/ci.yml` → `H0.4`
5. **No proof the four containers come up and listen** — `tests/gate/test_v0_stack.py` → `V0`
6. **No onboarded HA, no API token** — human → `H1.0`
7. **No stdlib audio resampler** — `tests/helpers/audio.py`, `tests/test_audio.py` → `H1.1`
8. **No HA API client, Whisper and Piper not registered in HA** —
   `tests/helpers/ha_client.py`, `scripts/ha_add_wyoming.py`,
   `tests/test_ha_wyoming_entries.py` → `H1.2`
9. **No Assist pipeline** — `scripts/ha_create_pipeline.py`,
   `tests/test_ha_pipeline.py` → `H1.3`
10. **No Wyoming client, no audio fixtures** — `tests/helpers/wyoming_client.py`,
    `tests/fixtures/**`, `tests/test_wyoming.py` → `H1.4`
11. **No end-to-end proof of speech → HA → speech** — `tests/gate/test_v1_voice.py` → `V1`,
    plus the browser check the doc's §8 calls for → `V1h` (human)
12. **No model in Ollama, no proof it answers** — `scripts/ollama_pull.sh`,
    `tests/test_ollama.py` → `H2.1`; `tests/gate/test_v2_ollama.py` → `V2`
13. **README does not describe the real commands** — `README.md` → `H3.1`;
    fresh-clone walkthrough → `V3` (human)

## Execution model

- **Package = one issue** = one bounded change, one branch, one `SCOPE.json`,
  one worker agent, one `[READY]` PR.
- **Parallel by default, sequential by declaration.** Independent packages run
  concurrently up to a **WIP cap of 3**. The cap is 3 rather than 4 because
  every stack-dependent package shares one Docker daemon and one Home Assistant
  on this host. **A gate is dispatched alone**: the coordinator waits until no
  `stack`-marked package is active, then dispatches the gate as the only item
  in its wave. Dependencies are declared in three mirrored places: the
  `Depends on:` line, `SCOPE.json.dependsOn`, and each phase's blocking gate.
- **Human packages** (`H1.0`, `V1h`, `V3`) have no branch, so `dependsOn` cannot
  name them. A package whose `Depends on:` line names a human package is queued
  only when that issue is **closed**, regardless of `dependsOn`. The coordinator
  checks issue state each cycle.
- **Repos:** `nodots/nodots-home-ai` (host repo and only target repo); default
  branch `main`. Workers run in git worktrees under `~/Code/nodots-home-ai-wt/<branch>`.
  No worker ever commits on `main`.
- **Frozen boundaries.** Every package's `forbiddenPaths` excludes
  `compose.yaml` and `.env.example` (owned by `H0.2`), `Makefile`,
  `requirements.txt`, `pytest.ini`, `tests/conftest.py` and
  `tests/helpers/env.py` (owned by `H0.1`; every later package imports the last
  two), `.claude/**` and `CLAUDE.md` (owned by `H0.3`), `.github/**` (owned by
  `H0.4`), `.gitignore` (committed in Step 0), and
  `docs/home-ai-server-setup.md` (frozen input). A change to any of these after
  its owner merges is a new package, dispatched alone.
- **The stack is a singleton.** Feature packages may run `make up` (idempotent)
  and never `make down`. If `make up` fails, the worker writes `BLOCKER.md`
  (`kind: external`, reference: `make ps` output). Only gates restart the stack.
- **Coordinator ↔ worker via files.** Workers escalate with `BLOCKER.md`, hand
  off with `HANDOFF.md`. Both are committed on the branch (never ignored), since
  `sync-cells.sh` derives `cell:blocked` from `BLOCKER.md` on the branch. The
  coordinator manages boundaries, unblocks, sequences merges. It does not write
  feature code.
- **Status lifecycle:** queued → active → awaiting-review → merged. A package is
  queued only once every branch in its `dependsOn` has merged and every human
  package on its `Depends on:` line is closed. Labels are set once at filing
  (Step 0.4) and never hand-changed afterwards; `sync-cells.sh` derives them
  each cycle.
- **Cycle contract and stopping condition.** Every cycle ends with what moved
  (named, with its artifact), an exhaustion statement citing live counts, or an
  alarm. After **3** consecutive cycles with no movement, the coordinator stops
  and reports. After any compaction it re-derives wave state from the tracker
  and the PRs before acting.
- **Execution profiles** are declared per package in `SCOPE.json.execution`.
  `window` is "session default, autocompact on" throughout; the coordinator may
  resolve differently at dispatch and logs it.
- **Test invocation contract.** `make test` and `make gate` append
  `$(PYTEST_ARGS)`; the form is `make gate PYTEST_ARGS="-k v0 -ra"`. Helpers are
  imported as `from helpers.env import load_env` (`pytest.ini` sets
  `pythonpath = tests`). Scripts under `scripts/` accept `--url` and `--token`
  overriding `.env`, so a test can point a script at a stub without touching the
  shared `.env`. Environment variables override `.env` values in `load_env()`.

## Definition of done (every package)

- [ ] Acceptance criteria met, with the failing test written before the change
- [ ] `make test` passes on the worker's tree with **0 skipped** (the harness fails on any skip); `make lint` passes
- [ ] `SCOPE.json` respected (no edits outside `allowedPaths`; PR diff read against it at review)
- [ ] Evidence stamp on the PR: `VERIFIED: <suite> @ <full head sha>` with the command and its summary line
- [ ] `[READY]:` PR opened, title carries the package ID, body links the issue

## Success criteria (epic)

- [ ] From a fresh clone, `make init && make venv && make up` yields four running
      containers named `homeassistant`, `wyoming-whisper`, `wyoming-piper`,
      `ollama`, and `make test` passes with 0 skipped (`V0`).
- [ ] A 16 kHz WAV of the phrase "what time is it", sent through the HA Assist
      pipeline over the WebSocket API, produces a Whisper transcript containing
      "time", an HA response of type `query_answer` whose text contains a digit,
      and a Piper WAV whose bytes are non-empty and which Whisper transcribes
      back to non-empty text (`V1`).
- [ ] Unauthenticated WebSocket access is rejected; an unknown pipeline is
      refused; an utterance naming a non-existent entity surfaces
      `response_type: error` through the pipeline (`V1`).
- [ ] Ken speaks to the Assist dialog in a browser and hears Piper reply (`V1h`).
- [ ] Ollama serves `qwen3:8b` and the model survives `make down && make up` (`V2`).
- [ ] `docs/home-ai-server-setup.md` is unchanged; `README.md` describes the
      real commands (`V3`).

## Out of scope

- **The router layer** (doc §9: classification, model selection, fallback, tool
  access, context, normalization) — deliberately excluded by the doc itself.
  Inherited by a future program `R`, to be planned after `V1` passes.
- **Ollama as an HA conversation agent** (the HA "Ollama" integration) — the
  doc's §6 pins the conversation agent to Home Assistant. Inherited by program `R`.
- **Scripted HA onboarding** (`scripts/ha_onboard.py`) — possible, not needed on
  this host. Filed as a follow-up only if `V3` or a second host needs it.
- **GPU acceleration** (ROCm for Whisper or Ollama on the AMD device) and any
  Whisper model larger than `tiny-int8` — doc §10 defers this until the stack is
  reliable. Not planned.
- **Voice satellites, wake word, LAN exposure, TLS, reverse proxy** — not planned.
- **Home Assistant OS / Supervisor / add-ons** — doc §10 chooses HA Container.
- **Any edit to `docs/home-ai-server-setup.md`** — it is the frozen input to this
  program. Corrections go in `README.md` via `H3.1`.

## Before dispatch (Step 0 — human, one sitting)

These are not packages. They create the ground the packages stand on, and they
include the only commit that will ever land directly on `main`.

1. `git init` in `~/Code/nodots-home-ai`. Create `.gitignore` with exactly:
   `.venv/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `.agentic/`,
   `.env`. (`BLOCKER.md`, `HANDOFF.md` and `SCOPE.json` are **not** ignored;
   the first two must reach the branch for label derivation.) Commit
   `docs/` and `.gitignore` on `main` as the initial commit;
   `gh repo create nodots/nodots-home-ai --private --source . --push`.
2. Run the skill's `assets/scripts/bootstrap-github-labels.sh` against the repo;
   add label `program:home-ai`.
3. Confirm the `agentic-work-packages` plugin is enabled for this repo so its
   `PreToolUse` scope hook and `Stop` handoff hook are live (verified on this
   machine: the plugin's `hooks/hooks.json` wires both). `H0.3` installs the
   worker contract; until it merges, wave 1 workers are briefed from the skill's
   `assets/worker-contract.md` directly.
4. File the epic, then every package and gate below, with `gh issue create --body-file`.
   **Titles begin with the package ID** (`H0.1 — …`, `V0 gate — …`) so
   `sync-cells.sh` can match branches. Labels at filing:
   - `H0.1`, `H0.2`, `H0.3`: `agent-ready,cell:queued,program:home-ai`
   - every other agent package and gate: `agent-ready,program:home-ai` (no
     `cell:*` label until its dependencies merge; the coordinator adds
     `cell:queued` then)
   - `H1.0`, `V1h`, `V3`: `program:home-ai` only — never `agent-ready`
   Fill the `#N` placeholders in §Workstreams, then re-edit the epic body.
5. Approve the epic. Only then does wave 1 dispatch.

## Mechanical validation (planner's report)

| Check | Result |
|---|---|
| Every `allowedPaths` glob matches a real path | **Deferred** — the tree is empty; every glob names a path its package creates. The coordinator re-runs this check against `main` after Phase 0 merges, before wave 2. |
| No two parallel packages overlap in `allowedPaths` | Pass — see §Path ownership. The two sequential overlaps (`README.md`: H0.3 → H3.1; `tests/gate/__init__.py`: V0 only) are ordered by dependency. |
| Every `dependsOn` names a declared branch | Pass |
| Dependency graph acyclic | Pass (H0.1/H0.2/H0.3 → H0.4 → V0 → {H1.1, H1.2 → H1.3, H1.4, H2.1} → {V1, V2} → H3.1 → V3) |
| Every phase ends in a gate | Pass (V0, V1 + V1h, V2, V3) |
| Wave 1 holds ≥ 2 dependency-free packages | Pass — H0.1, H0.2, H0.3 (three, filling the cap). H0.4 depends on H0.1 and takes the first freed slot |
| Human-judgement work not marked agent-ready | Pass — H1.0, V1h, V3 |
| Gates cannot edit what they verify | Pass — V0, V1, V2 `allowedPaths` are one test file each |

### Path ownership

| Path | Owner | Everyone else |
|---|---|---|
| `.gitignore` | Step 0 (human) | frozen |
| `Makefile`, `requirements.txt`, `pytest.ini`, `tests/conftest.py`, `tests/helpers/__init__.py`, `tests/helpers/env.py`, `tests/test_harness.py` | H0.1 | forbidden |
| `compose.yaml`, `.env.example`, `tests/test_compose.py` | H0.2 | forbidden |
| `.claude/**`, `CLAUDE.md`, `README.md` (skeleton) | H0.3 | forbidden (README reopened for H3.1 only) |
| `.github/**`, `tests/test_ci_canary.py` (transient, absent at PR head) | H0.4 | forbidden |
| `tests/gate/__init__.py`, `tests/gate/test_v0_stack.py` | V0 | forbidden |
| `tests/helpers/audio.py`, `tests/test_audio.py` | H1.1 | forbidden |
| `tests/helpers/ha_client.py`, `scripts/ha_add_wyoming.py`, `tests/test_ha_wyoming_entries.py` | H1.2 | forbidden |
| `scripts/ha_create_pipeline.py`, `tests/test_ha_pipeline.py` | H1.3 | forbidden |
| `tests/helpers/wyoming_client.py`, `tests/fixtures/**`, `tests/test_wyoming.py` | H1.4 | forbidden |
| `tests/gate/test_v1_voice.py` | V1 | forbidden |
| `scripts/ollama_pull.sh`, `tests/test_ollama.py` | H2.1 | forbidden |
| `tests/gate/test_v2_ollama.py` | V2 | forbidden |
| `README.md` (final) | H3.1 | forbidden |
| `docs/**` | nobody | frozen (the epic file is not edited after filing) |

## Workstreams & packages

**Phase 0 · Scaffold (`nodots/nodots-home-ai`)** — wave 1 is H0.1–H0.3; H0.4 follows H0.1
- [ ] #N · H0.1 Test harness, venv and Makefile
- [ ] #N · H0.2 Compose stack, env contract and data root
- [ ] #N · H0.3 Worker contract, CLAUDE.md and README skeleton
- [ ] #N · H0.4 CI: lint and stack-free tests
- [ ] #N · **V0 gate** — four containers up, four ports answering, clean restart

**Phase 1 · Home Assistant voice pipeline** — after V0
- [ ] #N · H1.0 HA onboarding and API token (**held for Ken**)
- [ ] #N · H1.1 Stdlib audio resampler (no stack; parallel with H1.0)
- [ ] #N · H1.2 HA API client and Wyoming config entries by script
- [ ] #N · H1.3 Assist pipeline by script (Whisper → HA → Piper)
- [ ] #N · H1.4 Wyoming clients and committed 16 kHz fixtures
- [ ] #N · **V1 gate** — speech → HA → speech over the API, three negatives
- [ ] #N · **V1h gate** — browser Assist dialog (**held for Ken**)

**Phase 2 · Ollama model server** — after V0, parallel with Phase 1
- [ ] #N · H2.1 Model pull script and generate test
- [ ] #N · **V2 gate** — model persists across restart, unknown model rejected

**Phase 3 · Handoff** — after V1, V1h and V2
- [ ] #N · H3.1 README reflects the real commands and the router handoff
- [ ] #N · **V3 gate** — fresh-clone walkthrough (**held for Ken**)

## References

- Design input: `docs/home-ai-server-setup.md` (frozen)
- Skill: `agentic-work-packages` v1.2.1 — `references/cell.md`, `references/gate.md`, `references/working-agreements.md`
- External APIs each package must verify at its source before coding (working
  agreements §Verify external claims): Wyoming protocol event names
  (`rhasspy/wyoming`); HA REST config-flow endpoints
  (`homeassistant/components/config/config_entries.py`); HA
  `assist_pipeline/run` WebSocket events **and its `tts_audio_output` option**
  (`homeassistant/components/assist_pipeline/websocket_api.py`, `pipeline.py`);
  HA `conversation` response `response_type` values (`query_answer`,
  `action_done`, `error`) in `homeassistant/components/conversation`; Ollama
  `/api/generate` and the `think` field.
- Reviewer-confirmed at high confidence (still verify at package start):
  Wyoming `Describe`→`Info`; STT/TTS event sequences; config-flow two-step
  POST; WebSocket auth handshake; `assist_pipeline/run` binary framing with the
  one-byte handler id and empty-frame terminator; `conversation.home_assistant`
  engine id; `/api/` → 401; Ollama `think` (0.9+), `options.num_predict`.
  Reviewer-flagged as **wrong** and corrected here: TTS proxy URL requiring
  auth (it does not); onboarding having no API path (it has one).

---

## Decisions log

- **2026-09-25 — Test language is Python, not TypeScript:** the reference
  Wyoming client (`wyoming` on PyPI) exists only in Python, Node 20 on this host
  has no global WebSocket, and the venv needs no extra installer. Reversible:
  the tests exercise network protocols only, so a later port to another language
  touches no product surface.
- **2026-09-25 — Data root is `${HOME_AI_DATA:-${HOME}/home-ai}`, env file is
  `${HOME_AI_DATA}/.env`; the Makefile exports `HOME_AI_DATA` and `make init`
  writes the real absolute path into `.env`:** worktree isolation would otherwise
  give every package its own un-onboarded HA (Context §2). Reversible by editing
  `compose.yaml` and the Makefile only.
- **2026-09-25 — Compose project name pinned to `home-ai`; `TZ`,
  `WHISPER_MODEL`, `PIPER_VOICE` parameterised from `.env` rather than
  hard-coded as in doc §2:** so every worktree addresses the same containers and
  the tunables live in one file. Reversible, same files.
- **2026-09-25 — Wyoming hosts registered as `127.0.0.1`:** HA runs in host
  network mode. Reversible by re-running `scripts/ha_add_wyoming.py` with
  `WYOMING_HOST` set.
- **2026-09-25 — HA onboarding held for Ken although an API path exists:** the
  owner account is his. Reversible: `scripts/ha_onboard.py` is a follow-up
  package if ever needed (Out of scope).
- **2026-09-25 — Audio fixtures are committed WAV files at 16 kHz mono 16-bit:**
  generated once by Piper, resampled, checked in (< 200 KB). Gates assert
  against a fixed input. Regeneration is a script in `H1.4`, run by hand.
- **2026-09-25 — Missing token or stack is a failure, not a skip; the harness
  fails any session with a skip:** working agreements §A gate that has never run
  is not a gate.
- **2026-09-25 — The `stack` suite is stateful against the singleton:** one
  HA, one Ollama, no per-test isolation. Tests that need a "before" state reset
  it themselves. Reversible only by giving each worktree its own stack, which
  Context §1 rules out on this host.
- **2026-09-25 — Feature packages may `make up`, never `make down`; a gate
  runs alone in its wave:** one Docker daemon, fixed ports; a restart under an
  active `stack` package produces infrastructure reds that cost cycles.
- **2026-09-25 — Human packages gate their dependants by issue state:** they
  have no branch for `dependsOn` to name.
- **2026-09-25 — `.gitignore` is a Step 0 human commit, and never ignores
  `BLOCKER.md` or `HANDOFF.md`:** wave-1 workers need it before any package
  merges, and label derivation reads blockers from the branch.
- **2026-09-25 — Model tiers are stated as tiers:** the session default for
  feature packages, cheapest for mechanical (`H0.3`, `H0.4`, `H3.1`), strongest
  for gates.

---

## Review record

- **2026-09-25 — adversarial plan review (independent agent, read-only):**
  5 blockers, 12 should-fix, 9 nits. All folded into this draft v2. The
  blockers were: the `.env.example` `HOME_AI_DATA` placeholder reaching Compose
  verbatim; the TTS-URL auth negative HA cannot satisfy; gates restarting the
  stack under active packages; H0.4's skip canary unsatisfiable within its
  lane plus a `grep -v` guard that never fails; V1/H1.3 positives that pass on
  "Sorry, I couldn't understand". Renumbering: H1.1 was split into H1.1
  (resampler, no stack) and H1.4 (Wyoming clients + fixtures) before filing,
  which is the only moment renumbering is permitted.

---

## Progress log (live)

_(empty — updated by the coordinator each cycle: what moved and the artifact
proving it, or the exhaustion counts, or an alarm)_

---
---

# Packages

Each section below is one issue body, ready for `gh issue create --body-file`
after `#N` placeholders are filled. The `SCOPE.json` blocks are copied verbatim
to `.agentic/cells/<branch>/SCOPE.json` at dispatch.

Shared `forbiddenPaths` base, referenced as **FROZEN** below and expanded in
each block:

```
"docs/**", "compose.yaml", ".env.example", ".gitignore", "Makefile",
"requirements.txt", "pytest.ini", "tests/conftest.py", "tests/helpers/env.py",
".claude/**", "CLAUDE.md", ".github/**", ".agentic/**"
```

---

## H0.1 — Test harness, venv and Makefile

**Part of** #EPIC · **Phase 0 · Scaffold** · **Repo:** `nodots/nodots-home-ai`

### Goal
Give every later package one way to install, run and lint tests, and one way to
drive the stack, so that no package invents its own runner and no gate can be
"green" by running nothing. Without this, `V0` has no `make test` to call and
skips cannot be counted.

### Scope of work
- `requirements.txt`: `pytest`, `wyoming`, `websockets`, `requests`, `ruff`.
  Pin with `==` to the versions resolved on the day. Nothing else; `numpy` and
  `python-dotenv` are deliberately absent (stdlib does both jobs here).
- `pytest.ini`: register markers `stack` (needs the running stack) and `gate`
  (restarts the stack); `addopts = -ra --strict-markers`; `pythonpath = tests`
  so helpers import as `from helpers.env import load_env`.
- `Makefile`, first lines `SHELL := /bin/bash`, `HOME_AI_DATA ?= $(HOME)/home-ai`,
  `export HOME_AI_DATA`, `PYTEST_ARGS ?=`. Targets, `.PHONY`:
  - `init` — create `$(HOME_AI_DATA)/{homeassistant,whisper,piper,ollama}`
    (bash brace expansion; `/bin/sh` is dash on this host and would create one
    literal directory); if `$(HOME_AI_DATA)/.env` is absent, copy `.env.example`
    to it and rewrite its `HOME_AI_DATA=` line to the real absolute value with
    `sed`. Never overwrite an existing `.env`.
  - `venv` — `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`.
  - `up`, `down`, `ps`, `logs`, `pull` — `docker compose --env-file $(HOME_AI_DATA)/.env <verb>`
    (`up` is `up -d`). The compose file is `compose.yaml` at the repo root with
    `name: home-ai`; this is the contract with `H0.2`.
  - `test` — `.venv/bin/pytest -m "not gate" $(PYTEST_ARGS)`.
  - `gate` — `.venv/bin/pytest -m gate $(PYTEST_ARGS)`.
  - `lint` — `.venv/bin/ruff check .`.
- `tests/helpers/env.py`: `load_env(path=None) -> dict[str, str]` reading
  `${HOME_AI_DATA:-~/home-ai}/.env` (`os.path.expanduser`; KEY=VALUE; `#`
  comments; no interpolation), then **overlaying `os.environ`** so a test or a
  worker can override any key without touching the shared file.
  `require(env, key) -> str` raises `RuntimeError` naming the key, the file
  path and `.env.example`; for `HA_TOKEN` specifically the message also names
  `H1.0`. The key list is not hard-coded here; `.env.example` (`H0.2`) owns it.
- `tests/conftest.py`: session fixtures `env` (the dict) and `data_root`
  (`Path`); and a `pytest_sessionfinish` hook that sets a non-zero
  `session.exitstatus` and prints `SKIPS ARE FAILURES: <n> skipped` whenever
  `terminalreporter.stats` contains `skipped`. This is the skip guard for every
  machine, including CI.
- `tests/test_harness.py`: the failing-first tests below. They need no stack.
- Do not create `compose.yaml` or `README.md`; other wave-1 packages own them.

### SCOPE.json
```json
{
  "feature": "test-harness",
  "project": "nodots-home-ai",
  "branch": "feat/h0-1-test-harness",
  "allowedPaths": [
    "Makefile", "requirements.txt", "pytest.ini",
    "tests/conftest.py", "tests/helpers/__init__.py", "tests/helpers/env.py",
    "tests/test_harness.py"
  ],
  "forbiddenPaths": [
    "docs/**", "compose.yaml", ".env.example", ".gitignore",
    ".claude/**", "CLAUDE.md", "README.md", ".github/**", ".agentic/**",
    "scripts/**", "tests/gate/**", "tests/fixtures/**"
  ],
  "dependsOn": [],
  "estimatedScope": "venv + pytest + ruff + Makefile verbs; env loader with environ overlay; skip guard; harness self-test",
  "execution": {
    "model": "session default",
    "pattern": "implement+review",
    "window": "session default, autocompact on",
    "agents": []
  }
}
```

### Acceptance criteria
- [ ] `tests/test_harness.py` covers, each failing before the code exists:
      `test_load_env_parses_file` (comment and blank lines ignored),
      `test_environ_overrides_file`, `test_require_missing_ha_token_names_h1_0`
      (message contains `HA_TOKEN`, the path, `.env.example`, `H1.0`), and
      `test_require_other_key_does_not_name_h1_0`.
- [ ] `test_harness.py::test_make_init_on_temp_root`: `make init HOME_AI_DATA=<tmp>`
      creates the four directories and an `.env` whose `HOME_AI_DATA=` line
      equals `<tmp>`; a second run leaves a modified `.env` untouched.
- [ ] `test_harness.py::test_skip_guard_fails_session`: a `pytest` subprocess
      on a temp test file containing one `pytest.skip` exits non-zero and prints
      `SKIPS ARE FAILURES`.
- [ ] `make venv && make test` prints a summary with no `skipped` and exits 0
      on a tree with no stack running; `make lint` exits 0;
      `make -n up` prints a line containing `--env-file <HOME>/home-ai/.env up -d`.
- [ ] Tests pass · lint passes
- [ ] `[READY]:` PR opened, linked to this package

### Dependencies
- **Depends on:** none · **Parallelizable:** yes — alongside H0.2, H0.3.

---

## H0.2 — Compose stack, env contract and data root

**Part of** #EPIC · **Phase 0 · Scaffold** · **Repo:** `nodots/nodots-home-ai`

### Goal
Turn doc §2 into a `compose.yaml` that works from any worktree against one shared
data root, with every tunable in one `.env`. This prevents the failure where two
packages each bring up their own Home Assistant and the onboarding token from
`H1.0` applies to neither.

### Scope of work
- `compose.yaml`: the four services from `docs/home-ai-server-setup.md` §2,
  verbatim in image, ports, `restart`, `network_mode`, `privileged`,
  `stop_grace_period`, with these logged deviations:
  - top-level `name: home-ai`;
  - every bind mount uses `${HOME_AI_DATA:?}/<service>` in place of `./<service>`;
  - `TZ: ${TZ:?}`; whisper `--model ${WHISPER_MODEL:?}`; piper `--voice ${PIPER_VOICE:?}`.
    The `:?` form makes a missing variable a loud `config` failure.
- `.env.example` — the full key list, with doc defaults:
  `HOME_AI_DATA=/ABSOLUTE/PATH/REWRITTEN/BY/make-init` (comment: `make init`
  replaces this line; do not use `~`), `TZ=America/Mexico_City`,
  `WHISPER_MODEL=tiny-int8`, `PIPER_VOICE=en_US-lessac-medium`,
  `WHISPER_PORT=10300`, `PIPER_PORT=10200`, `WYOMING_HOST=127.0.0.1`,
  `HA_URL=http://localhost:8123`, `HA_TOKEN=` (comment: filled by H1.0),
  `OLLAMA_URL=http://localhost:11434`, `OLLAMA_MODEL=qwen3:8b`, `LAN_IP=`.
- `tests/test_compose.py` (no `stack` marker; runs in CI): builds a temp `.env`
  from `.env.example` with `HOME_AI_DATA` set to a temp dir, shells
  `docker compose --env-file <tmp> config --format json` with
  `DOCKER_HOST=unix:///nonexistent` in the subprocess environment (so the
  "needs no daemon" claim can fail), and asserts against the JSON.
- Do not touch the Makefile or `.gitignore`. To run tests before `H0.1` merges,
  use a throwaway venv with `pytest` only — do not add a requirements file.

### SCOPE.json
```json
{
  "feature": "compose-stack",
  "project": "nodots-home-ai",
  "branch": "feat/h0-2-compose-stack",
  "allowedPaths": ["compose.yaml", ".env.example", "tests/test_compose.py"],
  "forbiddenPaths": [
    "docs/**", ".gitignore", "Makefile", "requirements.txt", "pytest.ini",
    ".claude/**", "CLAUDE.md", "README.md", ".github/**", ".agentic/**",
    "scripts/**", "tests/gate/**", "tests/helpers/**", "tests/conftest.py"
  ],
  "dependsOn": [],
  "estimatedScope": "compose.yaml (4 services, external data root), .env.example, daemon-free config test",
  "execution": {
    "model": "session default",
    "pattern": "solo",
    "window": "session default, autocompact on",
    "agents": []
  }
}
```

### Acceptance criteria
- [ ] `test_compose.py::test_four_services_named_as_doc` asserts service names
      and `container_name` values `homeassistant`, `wyoming-whisper`,
      `wyoming-piper`, `ollama`, and project `name` `home-ai`.
- [ ] `test_compose.py::test_ports_and_host_network` asserts whisper `10300`,
      piper `10200`, ollama `11434` published, and `network_mode: host` +
      `privileged: true` on homeassistant.
- [ ] `test_compose.py::test_volumes_under_data_root` asserts every bind source
      starts with the temp `HOME_AI_DATA` value, not with `./`.
- [ ] `test_compose.py::test_missing_env_fails_loudly` asserts `config` exits
      non-zero and stderr names `HOME_AI_DATA` when the env file lacks it.
- [ ] All four pass with `DOCKER_HOST=unix:///nonexistent` (no daemon).
- [ ] Tests pass · lint passes (run `ruff` from the throwaway venv);
      `[READY]:` PR opened, linked to this package

### Dependencies
- **Depends on:** none · **Parallelizable:** yes — alongside H0.1, H0.3.

---

## H0.3 — Worker contract, CLAUDE.md and README skeleton

**Part of** #EPIC · **Phase 0 · Scaffold** · **Repo:** `nodots/nodots-home-ai`

### Goal
Install the checked-in worker contract every later worker runs under, and a
README skeleton so the repo root is not empty. Without the contract, each
dispatch briefs its worker differently.

### Scope of work
- Copy the skill's `assets/worker-contract.md` (v1.2.1, 157 lines) to
  `.claude/worker-contract.md`, byte for byte.
- `CLAUDE.md`, hand-authored, under 40 lines: one line importing
  `@.claude/worker-contract.md`; the singleton-stack rule (`make up` is allowed
  and idempotent; **never `make down`** outside a gate); data root and `.env`
  location; the frozen status of `docs/**`; the test invocation contract
  (`PYTEST_ARGS`, `from helpers.…` imports, `--url`/`--token` script flags);
  "run `make test` and report the summary line". No mention of any AI vendor
  in comments (repo rule).
- `README.md` skeleton: title, one-paragraph purpose, a "Quick start" section
  containing only the four verbs `make init`, `make venv`, `make up`, `make test`,
  and a "Layout" section reproducing doc §12 with the data root corrected to
  `~/home-ai/` beside the repo. Everything else is a `<!-- filled by H3.1 -->`
  marker.
- Do not create `.claude/settings.json` or copy the hooks: the plugin wires them
  (verified in the plugin's `hooks/hooks.json`). Note this in `CLAUDE.md`.

### SCOPE.json
```json
{
  "feature": "worker-contract",
  "project": "nodots-home-ai",
  "branch": "chore/h0-3-worker-contract",
  "allowedPaths": [".claude/worker-contract.md", "CLAUDE.md", "README.md"],
  "forbiddenPaths": [
    "docs/**", "compose.yaml", ".env.example", ".gitignore",
    "Makefile", "requirements.txt", "pytest.ini", ".github/**", ".agentic/**",
    "scripts/**", "tests/**", ".claude/settings.json", ".claude/hooks/**"
  ],
  "dependsOn": [],
  "estimatedScope": "copy contract, write CLAUDE.md, README skeleton",
  "execution": {
    "model": "cheapest",
    "pattern": "solo",
    "window": "session default, autocompact on",
    "agents": []
  }
}
```

### Acceptance criteria
- [ ] `diff <skill>/assets/worker-contract.md .claude/worker-contract.md` is empty
      (the command and its empty output go in the evidence stamp).
- [ ] `CLAUDE.md` first non-blank line is `@.claude/worker-contract.md`; the file
      contains the strings `never \`make down\``, `HOME_AI_DATA`, `PYTEST_ARGS`,
      `docs/`.
- [ ] `README.md` contains exactly the four quick-start verbs and at least one
      `filled by H3.1` marker.
- [ ] `[READY]:` PR opened, linked to this package

### Dependencies
- **Depends on:** none · **Parallelizable:** yes — alongside H0.1, H0.2.

---

## H0.4 — CI: lint and stack-free tests

**Part of** #EPIC · **Phase 0 · Scaffold** · **Repo:** `nodots/nodots-home-ai`

### Goal
Give the repo a check that runs on every PR, so that "tests pass" on a worker's
machine is confirmed by something that is not the worker. The stack-level tests
cannot run on a hosted runner (they need an onboarded HA on this host), so CI
runs the subset that needs neither a stack nor a token. The skip guard lives in
`H0.1`'s `conftest.py`, so CI inherits it without a shell trick.

### Scope of work
- `.github/workflows/ci.yml`: trigger on `pull_request` and `push` to `main`;
  `ubuntu-latest`; `actions/setup-python` 3.12; `pip install -r requirements.txt`;
  `ruff check .`; `pytest -m "not stack and not gate" -ra`.
- To prove the skip guard bites in CI, add `tests/test_ci_canary.py` containing
  one `pytest.skip("canary")` in a commit, observe the red run, then remove the
  file in a later commit. The file must be **absent at the PR head**; it is in
  `allowedPaths` only so the canary commit is not a lane violation.
- The workflow depends on `requirements.txt` and `pytest.ini` existing; those are
  `H0.1`'s. This package's branch is cut from `main` after `H0.1` merges.

### SCOPE.json
```json
{
  "feature": "ci",
  "project": "nodots-home-ai",
  "branch": "chore/h0-4-ci",
  "allowedPaths": [".github/workflows/ci.yml", "tests/test_ci_canary.py"],
  "forbiddenPaths": [
    "docs/**", "compose.yaml", ".env.example", ".gitignore",
    "Makefile", "requirements.txt", "pytest.ini", ".claude/**", "CLAUDE.md",
    "README.md", ".agentic/**", "scripts/**", "tests/conftest.py",
    "tests/helpers/**", "tests/gate/**", "tests/fixtures/**", "tests/test_harness.py", "tests/test_compose.py"
  ],
  "dependsOn": ["feat/h0-1-test-harness"],
  "estimatedScope": "one workflow: ruff + stack-free pytest; canary commit proving the skip guard, removed before READY",
  "execution": {
    "model": "cheapest",
    "pattern": "solo",
    "window": "session default, autocompact on",
    "agents": []
  }
}
```

### Acceptance criteria
- [ ] The workflow run on the PR head is green and its log shows `ruff` and
      `pytest` both executed with a collected-test count > 0 (link the run).
- [ ] The canary commit produced a red run whose log contains
      `SKIPS ARE FAILURES` (link it); `tests/test_ci_canary.py` does not exist
      at the PR head (`git ls-files tests/test_ci_canary.py` empty).
- [ ] The Actions tab shows the workflow **enabled** (working agreements
      §Verify CI is enabled) — state it in the PR body.
- [ ] `[READY]:` PR opened, linked to this package

### Dependencies
- **Depends on:** H0.1 (#N) · **Parallelizable:** yes — alongside H0.2, H0.3 if still open.

---

## V0 gate — four containers up, four ports answering, clean restart (blocking validation gate for Phase 0)

**Part of** #EPIC · **Phase 0 · Scaffold** · **Repo:** `nodots/nodots-home-ai`

### Goal
Prove that the scaffold actually starts the stack on this host, that all four
services answer on their ports, that the stack shuts down cleanly and comes
back, before Phase 1 and Phase 2 build on it. This is a blocking gate: nothing
in Phase 1 or Phase 2 dispatches until it passes. The gate **leaves the stack
running** so wave 2 does not open with blockers.

### Scope of work
- `tests/gate/__init__.py` (empty) and `tests/gate/test_v0_stack.py`, marked
  `gate` and `stack`. Uses only `subprocess` (`make`), `socket`, `requests`,
  and the `wyoming` client's `Describe` event (import from `wyoming.info`; do
  not write a client helper here — `H1.4` owns that). Timeouts: 10 minutes for
  the first `make up` (image pulls, model downloads), 300 s for readiness
  polling on each subsequent start.
- Sequence: `make init` → `make up` → readiness → assertions → `make down` →
  absence assertions → `make up` → readiness again → data-root assertions.
- First run on this host pulls ~4 GB of images plus the `tiny-int8` model and
  the Piper voice; the gate must tolerate that and log elapsed time.

### SCOPE.json
```json
{
  "feature": "v0-stack-gate",
  "project": "nodots-home-ai",
  "branch": "test/v0-stack-gate",
  "allowedPaths": ["tests/gate/test_v0_stack.py", "tests/gate/__init__.py"],
  "forbiddenPaths": [
    "docs/**", "compose.yaml", ".env.example", ".gitignore",
    "Makefile", "requirements.txt", "pytest.ini", ".claude/**", "CLAUDE.md",
    "README.md", ".github/**", ".agentic/**", "scripts/**",
    "tests/helpers/**", "tests/conftest.py", "tests/test_*.py"
  ],
  "dependsOn": ["feat/h0-1-test-harness", "feat/h0-2-compose-stack", "chore/h0-3-worker-contract", "chore/h0-4-ci"],
  "estimatedScope": "one gate test: make init/up, readiness on 4 ports, down, absence, up again, data-root check",
  "execution": {
    "model": "strongest available",
    "pattern": "gate-verify",
    "window": "session default, autocompact on",
    "agents": []
  }
}
```

### Verifier restatement
_(written by the verifier before Phase 0 packages are built)_
- Commands: `make init && make venv && make gate PYTEST_ARGS="-k v0 -ra"` then `make ps`
- Assertions:
  - `docker compose --env-file ~/home-ai/.env ps --format json` lists exactly
    `homeassistant`, `wyoming-whisper`, `wyoming-piper`, `ollama`, each `running`.
  - TCP connect succeeds on `127.0.0.1:{8123,10300,10200,11434}` within 300 s.
  - `GET http://localhost:8123/` → 200; `GET http://localhost:8123/api/` → 401
    (the API is up and requires auth — the negative case).
  - Wyoming `describe` to 10300 returns an `info` event whose `asr` list is
    non-empty; to 10200, whose `tts` list is non-empty.
  - `GET http://localhost:11434/api/tags` → 200 with a JSON `models` key.
  - After `make down`, none of the four container names appear in `docker ps -a`.
  - After the second `make up`, all four are `running` again and
    `~/home-ai/homeassistant/configuration.yaml` exists (the data root received
    HA's first write — the persistence boundary).
  - The stack is left running at the end.

### Acceptance criteria
- [ ] All assertions in the restatement hold, in one run, on this host; the
      evidence stamp carries the full pytest summary with elapsed time and no
      `skipped`.
- [ ] `GET /api/` without a token returns 401 (negative asserted).
- [ ] `make test` (non-gate suite) passes unchanged afterwards.
- [ ] Tests pass · lint passes
- [ ] `[READY]:` PR opened, linked to this gate

### Dependencies
- **Depends on:** H0.1, H0.2, H0.3, H0.4 (#N ×4) · **Blocking gate for:** Phase 1 (#N) and Phase 2 (#N). Dispatched alone in its wave.

---

## H1.0 — HA onboarding and API token (held for Ken)

**Part of** #EPIC · **Phase 1 · Home Assistant voice pipeline** · **Repo:** `nodots/nodots-home-ai`

**Not agent-ready.** Held for a human by decision (Decisions log): the owner
account is Ken's. An API path exists and is out of scope.

### Goal
Produce the long-lived access token every HA-facing package and gate needs.

### Scope of work (human)
1. With the stack up (`make up`; `V0` leaves it up), open `http://localhost:8123`
   and complete onboarding (doc §4): owner account, home name, location,
   analytics choice.
2. Profile → Security → Long-lived access tokens → create one named `home-ai-tests`.
3. Put it in `~/home-ai/.env` as `HA_TOKEN=<token>`. Never in the repo.
4. Verify: `curl -H "Authorization: Bearer $HA_TOKEN" http://localhost:8123/api/`
   returns `{"message": "API running."}`. Paste that line (token redacted) as the
   issue's closing comment, together with the HA version from `GET /api/config`.

### Acceptance criteria
- [ ] `~/home-ai/.env` has a non-empty `HA_TOKEN`
- [ ] The `curl` above returns `API running.` (comment on the issue, with HA version)
- [ ] Nothing committed; issue closed (this is what queues H1.2)

### Dependencies
- **Depends on:** V0 (#N) · **Parallelizable:** yes — alongside H1.1, H2.1.

---

## H1.1 — Stdlib audio resampler

**Part of** #EPIC · **Phase 1 · Home Assistant voice pipeline** · **Repo:** `nodots/nodots-home-ai`

### Goal
Provide the one piece of audio processing this program needs — 22 050 Hz Piper
output to the 16 kHz mono 16-bit PCM the HA pipeline STT stage expects — with
no third-party dependency and no stack, so it runs in CI and `H1.4` and `V1`
can build on a tested primitive.

### Scope of work
- `tests/helpers/audio.py`: `read_wav(bytes) -> (rate, channels, width, pcm)`,
  `write_wav(rate, pcm) -> bytes` (mono, 16-bit) via the stdlib `wave` module,
  and `resample_to_16k_mono(wav_bytes) -> bytes`. `audioop` is available on
  3.12 but deprecated; a ~30-line linear-interpolation resampler is preferred.
  Stereo input is averaged to mono. Non-16-bit input raises.
- `tests/test_audio.py` (no marker; runs in CI): synthesise a 1 s 440 Hz sine
  at 22 050 Hz in the test itself; no fixture files here.

### SCOPE.json
```json
{
  "feature": "audio-resampler",
  "project": "nodots-home-ai",
  "branch": "feat/h1-1-audio-resampler",
  "allowedPaths": ["tests/helpers/audio.py", "tests/test_audio.py"],
  "forbiddenPaths": [
    "docs/**", "compose.yaml", ".env.example", ".gitignore",
    "Makefile", "requirements.txt", "pytest.ini", ".claude/**", "CLAUDE.md",
    "README.md", ".github/**", ".agentic/**", "scripts/**",
    "tests/gate/**", "tests/fixtures/**", "tests/helpers/env.py",
    "tests/helpers/ha_client.py", "tests/helpers/wyoming_client.py", "tests/conftest.py"
  ],
  "dependsOn": ["test/v0-stack-gate"],
  "estimatedScope": "wave read/write + linear resampler, unit tests with synthetic sine",
  "execution": {
    "model": "session default",
    "pattern": "solo",
    "window": "session default, autocompact on",
    "agents": []
  }
}
```

### Acceptance criteria
- [ ] `test_audio.py::test_resample_header_and_duration` fails before
      `audio.py` exists; after, output header is 16 000 Hz, 1 channel, 16-bit,
      and duration within 2 % of the input.
- [ ] `test_audio.py::test_resample_preserves_tone`: zero-crossing count of the
      output over 1 s is within 5 % of 880 (a 440 Hz sine survives resampling).
- [ ] `test_audio.py::test_stereo_is_averaged` and
      `test_audio.py::test_non_16bit_raises` (negative).
- [ ] Tests pass · lint passes; `[READY]:` PR opened, linked to this package

### Dependencies
- **Depends on:** V0 (#N) · **Parallelizable:** yes — alongside H1.0, H1.2, H2.1.

---

## H1.2 — HA API client and Wyoming config entries by script

**Part of** #EPIC · **Phase 1 · Home Assistant voice pipeline** · **Repo:** `nodots/nodots-home-ai`

### Goal
Replace doc §5's click path with an idempotent script that registers Whisper and
Piper in Home Assistant through the config-flow API, and give later packages one
authenticated REST + WebSocket client. This prevents `V1` from depending on a
person having clicked through the integration dialog on this particular HA.

### Scope of work
- Verify at source first: the REST config-flow endpoints
  (`POST /api/config/config_entries/flow` with `{"handler": "wyoming"}` →
  `flow_id` + form; `POST /api/config/config_entries/flow/<flow_id>` with
  `{"host", "port"}` → `create_entry`, or `abort` with `already_configured`),
  the entry index (`GET /api/config/config_entries/entry`, with or without
  `?domain=`), and `DELETE /api/config/config_entries/entry/<id>`, in
  `homeassistant/components/config/config_entries.py`; and the `wyoming` user
  step schema in `homeassistant/components/wyoming/config_flow.py`. Record the
  HA version running and the source commit read, in the PR body. If the shape
  differs, follow the source, not this text.
- `tests/helpers/ha_client.py`: `HaClient(url, token)` with `get(path)`,
  `post(path, json)`, `delete(path)`, and `async ws_call(type, **payload)` that
  performs the `auth_required` → `auth` → `auth_ok` handshake over `websockets`
  and returns the `result`. An `auth_invalid` reply raises. No retries around a
  401. Construct from `env` with `HaClient.from_env(env)`.
- `scripts/ha_add_wyoming.py`: `--url`/`--token` flags override `env`; for
  each of `(WYOMING_HOST, WHISPER_PORT)` and `(WYOMING_HOST, PIPER_PORT)`, lists
  existing `wyoming` entries and creates one only if no entry has that host and
  port. Prints the resulting entry ids as JSON on stdout. Exit non-zero if the
  flow ends in anything but `create_entry` or `abort already_configured`.
- `tests/test_ha_wyoming_entries.py`, marked `stack`. The suite is stateful
  against the singleton (Decisions log): the first test **deletes every
  existing `wyoming` entry** before asserting the script creates two, so the
  failing-first claim is re-runnable.

### SCOPE.json
```json
{
  "feature": "ha-wyoming-entries",
  "project": "nodots-home-ai",
  "branch": "feat/h1-2-ha-wyoming-entries",
  "allowedPaths": ["tests/helpers/ha_client.py", "scripts/ha_add_wyoming.py", "tests/test_ha_wyoming_entries.py"],
  "forbiddenPaths": [
    "docs/**", "compose.yaml", ".env.example", ".gitignore",
    "Makefile", "requirements.txt", "pytest.ini", ".claude/**", "CLAUDE.md",
    "README.md", ".github/**", ".agentic/**", "scripts/ha_create_pipeline.py",
    "scripts/ollama_pull.sh", "tests/gate/**", "tests/helpers/env.py",
    "tests/helpers/wyoming_client.py", "tests/helpers/audio.py", "tests/fixtures/**", "tests/conftest.py"
  ],
  "dependsOn": ["test/v0-stack-gate"],
  "estimatedScope": "REST+WS client with auth handshake; idempotent wyoming config-entry script with --url/--token; entity assertions",
  "execution": {
    "model": "session default",
    "pattern": "implement+review",
    "window": "session default, autocompact on",
    "agents": []
  }
}
```

### Acceptance criteria
- [ ] `test_ha_wyoming_entries.py::test_script_creates_two_entries`: deletes
      existing `wyoming` entries, asserts zero, runs the script, asserts exactly
      two entries with ports 10300 and 10200.
- [ ] `test_ha_wyoming_entries.py::test_script_is_idempotent`: a second run
      creates nothing (still two entries) and exits 0.
- [ ] `test_ha_wyoming_entries.py::test_stt_and_tts_entities_exist`: `GET /api/states`
      contains at least one `stt.*` and one `tts.*` entity whose `state` is not
      `unavailable` (poll up to 60 s after entry creation).
- [ ] `test_ha_wyoming_entries.py::test_bad_token_rejected`: `HaClient` with token
      `x` gets 401 on REST and `auth_invalid` on WebSocket, each raising.
- [ ] `HA_TOKEN` comes from `env`; a missing token fails with the `H1.0`
      message, no skip.
- [ ] Tests pass · lint passes; `[READY]:` PR opened, linked to this package

### Dependencies
- **Depends on:** V0 (#N), H1.0 (#N, human — queued only when closed) · **Parallelizable:** yes — alongside H1.1, H2.1.

---

## H1.3 — Assist pipeline by script (Whisper → HA → Piper)

**Part of** #EPIC · **Phase 1 · Home Assistant voice pipeline** · **Repo:** `nodots/nodots-home-ai`

### Goal
Replace doc §6's click path: create the Assist pipeline that wires Whisper as
STT, the built-in Home Assistant conversation agent, and Piper as TTS, and make
it the preferred pipeline. Without this, `V1` has nothing to run.

### Scope of work
- Verify at source first: WebSocket commands `assist_pipeline/pipeline/list`,
  `assist_pipeline/pipeline/create`, `assist_pipeline/pipeline/set_preferred` and
  their fields (`name`, `language`, `conversation_engine`, `conversation_language`,
  `stt_engine`, `stt_language`, `tts_engine`, `tts_language`, `tts_voice`,
  `wake_word_entity`, `wake_word_id`) in
  `homeassistant/components/assist_pipeline/websocket_api.py`; and the
  `response_type` values of a conversation response
  (`homeassistant/components/conversation`). Record the commit read in the PR body.
- `scripts/ha_create_pipeline.py`: `--url`/`--token` flags override `env`;
  discovers the `stt.*` and `tts.*` entity ids from `GET /api/states` (do not
  hard-code `stt.faster_whisper` / `tts.piper`; assert exactly one of each and
  exit non-zero otherwise); creates a pipeline named `Local` with
  `conversation_engine: "conversation.home_assistant"`, language `en`,
  `tts_voice` = `PIPER_VOICE` from `env`; idempotent on the name; sets it
  preferred. Prints the pipeline id.
- `tests/test_ha_pipeline.py`, marked `stack`. Uses `HaClient` from `H1.2`.

### SCOPE.json
```json
{
  "feature": "ha-assist-pipeline",
  "project": "nodots-home-ai",
  "branch": "feat/h1-3-ha-assist-pipeline",
  "allowedPaths": ["scripts/ha_create_pipeline.py", "tests/test_ha_pipeline.py"],
  "forbiddenPaths": [
    "docs/**", "compose.yaml", ".env.example", ".gitignore",
    "Makefile", "requirements.txt", "pytest.ini", ".claude/**", "CLAUDE.md",
    "README.md", ".github/**", ".agentic/**", "scripts/ha_add_wyoming.py",
    "scripts/ollama_pull.sh", "tests/gate/**", "tests/helpers/**", "tests/fixtures/**", "tests/conftest.py"
  ],
  "dependsOn": ["feat/h1-2-ha-wyoming-entries"],
  "estimatedScope": "one idempotent script creating + preferring the Local pipeline; list/preferred assertions; stub negative",
  "execution": {
    "model": "session default",
    "pattern": "implement+review",
    "window": "session default, autocompact on",
    "agents": []
  }
}
```

### Acceptance criteria
- [ ] `test_ha_pipeline.py::test_local_pipeline_exists_with_wyoming_engines`:
      after the script, `pipeline/list` has exactly one pipeline named `Local`
      whose `stt_engine` starts with `stt.` and `tts_engine` starts with `tts.`,
      and `preferred_pipeline` equals its id.
- [ ] `test_ha_pipeline.py::test_script_is_idempotent`: second run leaves exactly one `Local`.
- [ ] `test_ha_pipeline.py::test_text_conversation_answers_time`:
      `POST /api/conversation/process {"text": "what time is it"}` returns
      `response.response_type == "query_answer"` and `speech.plain.speech`
      containing a digit. If the running HA lacks a current-time intent, that is
      a plan defect to file as `BLOCKER.md`, not an assertion to weaken.
- [ ] `test_ha_pipeline.py::test_unknown_entity_is_error_response`:
      `{"text": "turn on the kitchen light"}` returns `response_type == "error"`
      (no such entity on this HA) — the negative the pipeline must surface.
- [ ] `test_ha_pipeline.py::test_script_fails_when_engines_missing`: with
      `--url` pointed at a local `http.server` stub returning `[]` for
      `/api/states`, the script exits non-zero and never calls `pipeline/create`.
- [ ] Existing `tests/test_ha_wyoming_entries.py` passes unchanged;
      tests pass · lint passes; `[READY]:` PR opened, linked to this package

### Dependencies
- **Depends on:** H1.2 (#N) · **Parallelizable:** yes — alongside H1.1, H1.4, H2.1.

---

## H1.4 — Wyoming clients and committed 16 kHz fixtures

**Part of** #EPIC · **Phase 1 · Home Assistant voice pipeline** · **Repo:** `nodots/nodots-home-ai`

### Goal
Prove Whisper and Piper are functional, not merely running, by speaking the
Wyoming protocol to them directly, and produce the committed audio fixtures that
`V1` pushes through Home Assistant. Without a direct client, a `V1` failure
cannot be attributed to HA versus the speech services.

### Scope of work
- Verify the protocol at its source first (`rhasspy/wyoming`, `wyoming/asr.py`,
  `wyoming/tts.py`, `wyoming/audio.py`): STT is `Transcribe` → `AudioStart` →
  `AudioChunk`* → `AudioStop` → `Transcript`; TTS is `Synthesize` → `AudioStart`
  → `AudioChunk`* → `AudioStop`. Record the commit read in the PR body.
- `tests/helpers/wyoming_client.py`: `transcribe(host, port, wav_bytes) -> str`
  and `synthesize(host, port, text) -> bytes` (WAV, assembled with
  `helpers.audio.write_wav`), using `wyoming.client.AsyncTcpClient`. No
  fallback: a timeout or a missing `Transcript` raises.
- `tests/fixtures/what-time-is-it.wav` and `tests/fixtures/kitchen-light.wav`
  ("turn on the kitchen light"): generated by `synthesize()` from Piper,
  resampled with `helpers.audio.resample_to_16k_mono`, committed.
  `tests/fixtures/regenerate.py` (a script, not a test) rebuilds them;
  `tests/fixtures/README.md` records the Piper voice, HA-independent origin,
  and date.
- `tests/test_wyoming.py`, marked `stack`. Hosts and ports come from `env`
  (`WYOMING_HOST`, `WHISPER_PORT`, `PIPER_PORT`). No HA, no token.

### SCOPE.json
```json
{
  "feature": "wyoming-clients",
  "project": "nodots-home-ai",
  "branch": "feat/h1-4-wyoming-clients",
  "allowedPaths": ["tests/helpers/wyoming_client.py", "tests/fixtures/**", "tests/test_wyoming.py"],
  "forbiddenPaths": [
    "docs/**", "compose.yaml", ".env.example", ".gitignore",
    "Makefile", "requirements.txt", "pytest.ini", ".claude/**", "CLAUDE.md",
    "README.md", ".github/**", ".agentic/**", "scripts/**",
    "tests/gate/**", "tests/helpers/env.py", "tests/helpers/audio.py",
    "tests/helpers/ha_client.py", "tests/conftest.py", "tests/test_audio.py"
  ],
  "dependsOn": ["feat/h1-1-audio-resampler"],
  "estimatedScope": "wyoming STT/TTS client, 2 committed WAV fixtures + regenerate script, round-trip test",
  "execution": {
    "model": "session default",
    "pattern": "implement+test",
    "window": "session default, autocompact on",
    "agents": []
  }
}
```

### Verifier restatement
_(filled in by the verifier before implementation starts)_
- Commands: `make test PYTEST_ARGS="tests/test_wyoming.py -ra"`
- Tests: named below

### Acceptance criteria
- [ ] `test_wyoming.py::test_piper_synthesizes_nonempty_pcm`: `synthesize("what time is it")`
      returns a WAV longer than 0.5 s of 16-bit mono audio.
- [ ] `test_wyoming.py::test_whisper_roundtrip_kitchen_light`: Piper output for
      "turn on the kitchen light", resampled, transcribed by Whisper, contains
      both `kitchen` and `light` (case-insensitive).
- [ ] `test_wyoming.py::test_whisper_silence_returns_transcript_without_raising`:
      1 s of zeros yields a `Transcript` event (the client does not raise) whose
      text contains neither `kitchen` nor `time`. `tiny-int8` hallucinates short
      tokens on silence, so an empty-string assertion is not made.
- [ ] Committed fixtures are 16 000 Hz mono 16-bit and under 200 KB each;
      `regenerate.py` reproduces files with the same header.
- [ ] `tests/test_audio.py` passes unchanged.
- [ ] Tests pass · lint passes; `[READY]:` PR opened, linked to this package

### Dependencies
- **Depends on:** H1.1 (#N) · **Parallelizable:** yes — alongside H1.0, H1.2, H1.3, H2.1.

---

## V1 gate — speech → HA → speech over the API, three negatives (blocking validation gate for Phase 1)

**Part of** #EPIC · **Phase 1 · Home Assistant voice pipeline** · **Repo:** `nodots/nodots-home-ai`

### Goal
Prove the milestone in doc §8 minus the browser: a WAV of speech enters the HA
Assist pipeline, Whisper transcribes it, HA answers with a real query answer,
Piper speaks the answer, and the spoken answer is itself intelligible to
Whisper. This is a blocking gate: `H3.1` does not dispatch until it passes.
`V1h` covers the browser half.

### Scope of work
- Verify at source first: the `assist_pipeline/run` WebSocket command with
  `start_stage: "stt"`, `end_stage: "tts"`, `input: {"sample_rate": 16000}`,
  **and the `tts_audio_output` option** (request `wav`; if the running HA
  cannot honour it, that is a `BLOCKER.md`, since this host has no MP3
  decoder); the `run-start` event's `runner_data.stt_binary_handler_id`; binary
  frames are that one-byte id followed by PCM; an empty payload ends the audio;
  events `stt-end` (`stt_output.text`), `intent-end`
  (`intent_output.response.response_type`, `….speech.plain.speech`), `tts-end`
  (`tts_output.url`, `tts_output.mime_type`), `run-end`, `error`. Source:
  `homeassistant/components/assist_pipeline/websocket_api.py` and
  `pipeline.py`. Record the commit read.
- `tests/gate/test_v1_voice.py`, marked `gate` and `stack`. Uses `HaClient`
  (`H1.2`), `helpers.audio` (`H1.1`), the fixtures and `transcribe()` (`H1.4`).
  Restarts the stack once at the start (`make down && make up`) and waits for
  readiness, so the proof is against a cold start, then runs the scripts from
  `H1.2` and `H1.3` to show they are idempotent against a restarted HA. Leaves
  the stack running.

### SCOPE.json
```json
{
  "feature": "v1-voice-gate",
  "project": "nodots-home-ai",
  "branch": "test/v1-voice-gate",
  "allowedPaths": ["tests/gate/test_v1_voice.py"],
  "forbiddenPaths": [
    "docs/**", "compose.yaml", ".env.example", ".gitignore",
    "Makefile", "requirements.txt", "pytest.ini", ".claude/**", "CLAUDE.md",
    "README.md", ".github/**", ".agentic/**", "scripts/**",
    "tests/helpers/**", "tests/fixtures/**", "tests/conftest.py", "tests/test_*.py",
    "tests/gate/test_v0_stack.py", "tests/gate/test_v2_ollama.py", "tests/gate/__init__.py"
  ],
  "dependsOn": ["feat/h1-1-audio-resampler", "feat/h1-2-ha-wyoming-entries", "feat/h1-3-ha-assist-pipeline", "feat/h1-4-wyoming-clients"],
  "estimatedScope": "one gate test: cold restart, idempotent scripts, pipeline run with fixture audio as wav, TTS fetched and re-transcribed, three negatives",
  "execution": {
    "model": "strongest available",
    "pattern": "gate-verify",
    "window": "session default, autocompact on",
    "agents": []
  }
}
```

### Verifier restatement
_(the exact commands and assertions, written before H1.1–H1.4 are built)_
- Commands: `make gate PYTEST_ARGS="-k v1 -ra"`
- Assertions:
  - After `make down && make up`, both scripts exit 0 and report no new entries / pipeline.
  - `assist_pipeline/run` with `tests/fixtures/what-time-is-it.wav` and
    `tts_audio_output: "wav"` yields `stt-end` text containing `time`;
    `intent-end` with `response_type == "query_answer"` and speech containing a
    digit; `tts-end` with a `url` and `mime_type` `audio/wav`; `run-end`; and
    **no** `error` event.
  - `GET <tts url>` returns WAV bytes > 1 KB.
  - Those bytes, resampled and sent to Whisper directly, transcribe to a
    non-empty string (the answer is speech, not noise).
  - Negatives, at three distinct points:
    1. `assist_pipeline/run` on an unauthenticated socket is refused
       (`auth_invalid`, or the connection closes before any `result`);
    2. a run naming `pipeline: "does-not-exist"` returns an error result, not a run;
    3. a run with `tests/fixtures/kitchen-light.wav` reaches `intent-end` with
       `response_type == "error"` (no such entity) **and still reaches
       `tts-end`** (the error is spoken, not swallowed).
  - `make test` remains green afterwards, no `skipped`.

### Acceptance criteria
- [ ] Every assertion in the restatement holds in one run on this host; the
      evidence stamp carries the pytest summary and the three transcripts
      (fixture → STT, HA reply text, TTS → STT).
- [ ] The three negatives are asserted at three distinct points (WebSocket auth,
      unknown pipeline, error response through TTS).
- [ ] `tests/test_*.py` under `make test` pass unchanged, no `skipped`.
- [ ] Tests pass · lint passes
- [ ] `[READY]:` PR opened, linked to this gate

### Dependencies
- **Depends on:** H1.0 (#N, human), H1.1, H1.2, H1.3, H1.4 (#N ×4) · **Blocking gate for:** Phase 3 (#N). Dispatched alone in its wave; never while any `stack` package or V2 is active.

---

## V1h gate — browser Assist dialog (held for Ken)

**Part of** #EPIC · **Phase 1 · Home Assistant voice pipeline** · **Repo:** `nodots/nodots-home-ai`

**Not agent-ready.** Requires a microphone, a browser, and a human ear.

### Goal
The doc's §8 milestone names a browser voice client. `V1` proves the API path;
this proves the product path a person uses.

### Scope of work (human)
1. Open `http://localhost:8123`, click the Assist icon, choose the `Local`
   pipeline, click the microphone, say "what time is it".
2. Confirm the dialog shows a transcript, a reply, and that Piper audio plays.
3. Comment on the issue with the transcript shown and the reply text.

### Acceptance criteria
- [ ] Transcript contains "time"; a spoken reply is heard
- [ ] Issue comment records both strings and the HA version; issue closed

### Dependencies
- **Depends on:** V1 (#N) · **Blocking gate for:** `H3.1` (queued only when this issue is closed).

---

## H2.1 — Ollama model pull script and generate test

**Part of** #EPIC · **Phase 2 · Ollama model server** · **Repo:** `nodots/nodots-home-ai`

### Goal
Doc §7: put a small model in Ollama and prove the server answers. Independent
of Home Assistant. The failure this prevents is a future router built against
an Ollama nobody has ever seen return a completion on this CPU-only host.

### Scope of work
- `scripts/ollama_pull.sh` (`#!/usr/bin/env bash`, `set -euo pipefail`): reads
  `OLLAMA_MODEL` from `${HOME_AI_DATA:-$HOME/home-ai}/.env` unless `OLLAMA_MODEL`
  is already in the environment; `docker exec ollama ollama list` and pulls only
  if absent, printing `already present: <model>` when it is; exits non-zero on
  pull failure. ~5 GB download for `qwen3:8b`; progress to stderr.
- Verify at source first: Ollama `POST /api/generate` fields `model`, `prompt`,
  `stream`, `think`, `options.num_predict`, and the status for an unknown model
  (Ollama API docs for the version reported by `GET /api/version`). Record the version.
- `tests/test_ollama.py`, marked `stack`. CPU-only generation is slow: use
  `options.num_predict: 8`, `think: false`, a 180 s timeout, and assert on the
  content, never on latency.

### SCOPE.json
```json
{
  "feature": "ollama-model",
  "project": "nodots-home-ai",
  "branch": "feat/h2-1-ollama-model",
  "allowedPaths": ["scripts/ollama_pull.sh", "tests/test_ollama.py"],
  "forbiddenPaths": [
    "docs/**", "compose.yaml", ".env.example", ".gitignore",
    "Makefile", "requirements.txt", "pytest.ini", ".claude/**", "CLAUDE.md",
    "README.md", ".github/**", ".agentic/**", "scripts/ha_*.py",
    "tests/gate/**", "tests/helpers/**", "tests/fixtures/**", "tests/conftest.py"
  ],
  "dependsOn": ["test/v0-stack-gate"],
  "estimatedScope": "idempotent pull script; tags + generate assertions; unknown-model negative",
  "execution": {
    "model": "session default",
    "pattern": "solo",
    "window": "session default, autocompact on",
    "agents": []
  }
}
```

### Acceptance criteria
- [ ] `test_ollama.py::test_model_listed_after_pull` fails before the script
      exists; after one run, `GET /api/tags` lists `OLLAMA_MODEL`.
- [ ] `test_ollama.py::test_pull_is_idempotent`: second run exits 0 and its
      stdout contains `already present:` (no timing assertion).
- [ ] `test_ollama.py::test_generate_returns_text`: prompt "Reply with exactly
      the word PONG." returns a `response` containing `PONG` and `done: true`.
- [ ] `test_ollama.py::test_unknown_model_is_rejected`: `model: "no-such-model:1b"`
      returns a 4xx with an `error` body (verify the exact status at source; 404
      expected).
- [ ] Tests pass · lint passes; `[READY]:` PR opened, linked to this package

### Dependencies
- **Depends on:** V0 (#N) · **Parallelizable:** yes — alongside H1.0, H1.1, H1.2, H1.3, H1.4.

---

## V2 gate — model persists across restart, unknown model rejected (blocking validation gate for Phase 2)

**Part of** #EPIC · **Phase 2 · Ollama model server** · **Repo:** `nodots/nodots-home-ai`

### Goal
Prove the Ollama volume mapping in `compose.yaml` actually persists model data
across `make down && make up` (the persistence boundary from the working
agreements), and that generation works from a cold container. Blocking gate for
Phase 3.

### Scope of work
- `tests/gate/test_v2_ollama.py`, marked `gate` and `stack`: assert the model
  is listed; record the container's `StartedAt`; `make down && make up`; wait
  for `:11434`; assert `StartedAt` changed; assert the model is still listed
  **without** re-running the pull script; run one generate; assert
  `${HOME_AI_DATA}/ollama/models` is non-empty on disk. Leaves the stack running.

### SCOPE.json
```json
{
  "feature": "v2-ollama-gate",
  "project": "nodots-home-ai",
  "branch": "test/v2-ollama-gate",
  "allowedPaths": ["tests/gate/test_v2_ollama.py"],
  "forbiddenPaths": [
    "docs/**", "compose.yaml", ".env.example", ".gitignore",
    "Makefile", "requirements.txt", "pytest.ini", ".claude/**", "CLAUDE.md",
    "README.md", ".github/**", ".agentic/**", "scripts/**",
    "tests/helpers/**", "tests/fixtures/**", "tests/conftest.py", "tests/test_*.py",
    "tests/gate/test_v0_stack.py", "tests/gate/test_v1_voice.py", "tests/gate/__init__.py"
  ],
  "dependsOn": ["feat/h2-1-ollama-model"],
  "estimatedScope": "one gate test: restart, model survives, generate, on-disk check",
  "execution": {
    "model": "strongest available",
    "pattern": "gate-verify",
    "window": "session default, autocompact on",
    "agents": []
  }
}
```

### Verifier restatement
- Commands: `make gate PYTEST_ARGS="-k v2 -ra"`
- Assertions: model in `/api/tags` before and after restart with no pull in
  between; container `StartedAt` changed; generate returns `done: true`;
  `${HOME_AI_DATA}/ollama/models` contains files; unknown model → 4xx with
  `error`; `make test` green afterwards.

### Acceptance criteria
- [ ] All restatement assertions hold in one run; evidence stamp with summary.
- [ ] The restart happens inside the test and is visible in the log
      (`StartedAt` before and after).
- [ ] `tests/test_*.py` pass unchanged, no `skipped`.
- [ ] Tests pass · lint passes; `[READY]:` PR opened, linked to this gate

### Dependencies
- **Depends on:** H2.1 (#N) · **Blocking gate for:** Phase 3 (#N). Dispatched alone in its wave; never while any `stack` package or V1 is active.

---

## H3.1 — README reflects the real commands and the router handoff

**Part of** #EPIC · **Phase 3 · Handoff** · **Repo:** `nodots/nodots-home-ai`

### Goal
Replace the README skeleton's `filled by H3.1` markers with what the repo
actually does, so a fresh clone can reach `V1` without reading the epic, and
point the next program at the router boundary the doc's §9 describes.

### Scope of work
- Fill every marker in `README.md`: prerequisites (Docker Engine, Python 3.12,
  ~10 GB disk), the `make` verbs from the Makefile as merged, `PYTEST_ARGS`,
  the `H1.0` human step, the two HA scripts and their `--url`/`--token` flags,
  the Ollama script, the test markers (`stack`, `gate`) and what CI runs, the
  data root, and a "Next: the router" section quoting doc §9's bullet list
  verbatim and stating it is out of scope here.
- Corrections to the setup doc go here (e.g. `127.0.0.1` instead of the LAN IP;
  data root; parameterised `TZ`), never in `docs/**`.
- No other file.

### SCOPE.json
```json
{
  "feature": "readme-final",
  "project": "nodots-home-ai",
  "branch": "docs/h3-1-readme-final",
  "allowedPaths": ["README.md"],
  "forbiddenPaths": [
    "docs/**", "compose.yaml", ".env.example", ".gitignore", "Makefile",
    "requirements.txt", "pytest.ini", ".claude/**", "CLAUDE.md", ".github/**",
    ".agentic/**", "scripts/**", "tests/**"
  ],
  "dependsOn": ["test/v1-voice-gate", "test/v2-ollama-gate"],
  "estimatedScope": "README: fill markers from merged Makefile/scripts; router handoff section",
  "execution": {
    "model": "cheapest",
    "pattern": "solo",
    "window": "session default, autocompact on",
    "agents": []
  }
}
```

### Acceptance criteria
- [ ] `grep -c 'filled by H3.1' README.md` prints 0.
- [ ] Every `make` verb named in the README exists in `Makefile` (`make -n <verb>`
      exits 0 for each; list them in the evidence stamp).
- [ ] `git diff main -- docs/` is empty.
- [ ] `[READY]:` PR opened, linked to this package

### Dependencies
- **Depends on:** V1 (#N), V1h (#N, human — queued only when closed), V2 (#N) · **Parallelizable:** no.

---

## V3 gate — fresh-clone walkthrough (held for Ken)

**Part of** #EPIC · **Phase 3 · Handoff** · **Repo:** `nodots/nodots-home-ai`

**Not agent-ready.** The judgement is whether the README is sufficient for a
person, which only a person can make.

### Scope of work (human)
1. `git clone` into a new directory with `HOME_AI_DATA` pointed at the existing
   `~/home-ai` (so onboarding is not repeated). Follow only `README.md`.
2. Reach `make test` green and `make gate` green.
3. Comment on the issue with the pytest summary lines and anything the README
   failed to say.

### Acceptance criteria
- [ ] Both summaries pasted, no `skipped`
- [ ] Any README gap filed as `H3.1b`, not fixed inline

### Dependencies
- **Depends on:** H3.1 (#N) · **Blocking gate for:** program `R` (router), not yet planned.
