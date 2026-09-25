#!/usr/bin/env bash
# Pull OLLAMA_MODEL into the running `ollama` container, only if it is absent.
#
# OLLAMA_MODEL comes from the environment when set and non-empty, otherwise
# from ${HOME_AI_DATA:-$HOME/home-ai}/.env.
# stdout: `already present: <model>` or `pulled: <model>`.
# stderr: pull progress and errors. Exit status is non-zero on any failure.
set -euo pipefail

env_file="${HOME_AI_DATA:-$HOME/home-ai}/.env"
model="${OLLAMA_MODEL:-}"

if [[ -z "$model" ]]; then
  if [[ ! -f "$env_file" ]]; then
    echo "ollama_pull: OLLAMA_MODEL is not set and $env_file does not exist; run make init" >&2
    exit 1
  fi
  # KEY=VALUE, split on the first '=', surrounding whitespace stripped; the
  # last assignment wins. Same rules as tests/helpers/env.py.
  model="$(sed -n 's/^[[:space:]]*OLLAMA_MODEL[[:space:]]*=[[:space:]]*//p' "$env_file" \
    | tail -n 1 | sed 's/[[:space:]]*$//')"
  if [[ -z "$model" ]]; then
    echo "ollama_pull: OLLAMA_MODEL is empty or missing in $env_file" >&2
    exit 1
  fi
fi

is_listed() {
  local listing
  # `set -e` is suspended inside an `if` condition, so the failure is explicit.
  if ! listing="$(docker exec ollama ollama list)"; then
    echo "ollama_pull: docker exec ollama ollama list failed" >&2
    exit 1
  fi
  awk 'NR > 1 { print $1 }' <<<"$listing" | grep -qxF -- "$model"
}

if is_listed; then
  echo "already present: $model"
  exit 0
fi

echo "ollama_pull: pulling $model" >&2
if ! docker exec ollama ollama pull "$model" >&2; then
  echo "ollama_pull: pull of $model failed" >&2
  exit 1
fi

if ! is_listed; then
  echo "ollama_pull: pull of $model exited 0 but ollama list does not show it" >&2
  exit 1
fi

echo "pulled: $model"
