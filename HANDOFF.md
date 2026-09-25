# HANDOFF: H0.3 — Worker contract, CLAUDE.md and README skeleton

## What was done

Initial delivery in PR #18, corrected after review to meet acceptance criterion 2.

### Review correction (after first stamp)

CLAUDE.md line 9 was corrected after review to include the literal string "never `make down`". Changed from "Never run `make down` outside a gate" to "Feature packages must never `make down`; only gates restart the shared singleton stack."

### Initial delivery (met)

All acceptance criteria met and delivered in PR #18:

1. `.claude/worker-contract.md` copied byte-for-byte from the agentic-work-packages v1.2.1 skill's assets/worker-contract.md (verified with empty diff)
2. `CLAUDE.md` hand-authored in 27 lines, importing the worker contract, stating the singleton-stack rule (never `make down` outside a gate), data root defaults to `~/home-ai`, test invocation with `PYTEST_ARGS`, and that scope/handoff hooks are wired by the plugin
3. `README.md` skeleton with title, purpose paragraph, four quick-start verbs in a section, corrected layout section showing data root at `~/home-ai/` beside the repo, and four markers for H3.1 completion

Evidence verified:
- Worker contract: diff is empty (byte-for-byte copy)
- CLAUDE.md: first line is `@.claude/worker-contract.md`; contains all required strings (never `make down`, HOME_AI_DATA, PYTEST_ARGS, docs/)
- README.md: four quick-start verbs present; four `filled by H3.1` markers
- CLAUDE.md: 27 lines (under 40-line limit)

## What is next

H0.3 depends on nothing and is dependency-free. The next work items are:
- H0.4 (CI: lint and stack-free tests) depends on H0.1 only
- Later feature packages depend on the freeze boundaries established here

## Cold-session notes

- The branch is `chore/h0-3-worker-contract` and is fully committed and pushed
- PR #18 is open with evidence stamp in a comment
- All files created are in allowedPaths: `.claude/worker-contract.md`, `CLAUDE.md`, `README.md`
- No `.claude/settings.json` or hooks were created; the plugin wires them
- No changes to `docs/`, `compose.yaml`, `.env.example`, `.gitignore`, `Makefile`, `requirements.txt`, `pytest.ini`, or `.github/**` (all forbidden by SCOPE.json)
