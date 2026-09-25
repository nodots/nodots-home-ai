"""Ollama model server: the configured model is pulled and answers a prompt.

API facts verified against the Ollama docs for the running server version
(``GET /api/version`` reported 0.34.4):
https://github.com/ollama/ollama/blob/v0.34.4/docs/api.md#generate-a-completion
https://github.com/ollama/ollama/blob/v0.34.4/docs/api/errors.mdx
"""

import subprocess
from pathlib import Path

import pytest
import requests
from helpers.env import Env, require

REPO_ROOT = Path(__file__).resolve().parents[1]
PULL_SCRIPT = REPO_ROOT / "scripts" / "ollama_pull.sh"

# A first pull of qwen3:8b is about 5 GB.
PULL_TIMEOUT = 3600
HTTP_TIMEOUT = 10
# CPU-only host: the first generate also loads the model. No latency assertion.
GENERATE_TIMEOUT = 180

pytestmark = pytest.mark.stack


def run_pull() -> subprocess.CompletedProcess:
    result = subprocess.run(
        [str(PULL_SCRIPT)],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=PULL_TIMEOUT,
    )
    assert result.returncode == 0, (
        f"{PULL_SCRIPT} exited {result.returncode}\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    return result


def test_model_listed_after_pull(env: Env) -> None:
    url = require(env, "OLLAMA_URL")
    model = require(env, "OLLAMA_MODEL")

    run_pull()

    tags = requests.get(f"{url}/api/tags", timeout=HTTP_TIMEOUT)
    assert tags.status_code == 200, f"GET /api/tags returned {tags.status_code}: {tags.text}"
    names = [entry["name"] for entry in tags.json()["models"]]
    assert model in names, f"{model} not in /api/tags models {names}"


def test_pull_is_idempotent(env: Env) -> None:
    model = require(env, "OLLAMA_MODEL")

    run_pull()
    second = run_pull()

    assert f"already present: {model}" in second.stdout.splitlines(), (
        f"second run did not report the model as present\n"
        f"stdout:\n{second.stdout}\nstderr:\n{second.stderr}"
    )


def generate(url: str, model: str, prompt: str) -> requests.Response:
    return requests.post(
        f"{url}/api/generate",
        json={
            "model": model,
            "prompt": prompt,
            "stream": False,
            "think": False,
            "options": {"num_predict": 8},
        },
        timeout=GENERATE_TIMEOUT,
    )


def test_generate_returns_text(env: Env) -> None:
    url = require(env, "OLLAMA_URL")
    model = require(env, "OLLAMA_MODEL")

    reply = generate(url, model, "Reply with exactly the word PONG.")

    assert reply.status_code == 200, f"/api/generate returned {reply.status_code}: {reply.text}"
    body = reply.json()
    print(f"response: {body.get('response')!r}")
    assert body.get("done") is True, f"done is not true: {body!r}"
    assert "PONG" in body.get("response", ""), f"response has no PONG: {body!r}"


def test_unknown_model_is_rejected(env: Env) -> None:
    url = require(env, "OLLAMA_URL")

    reply = generate(url, "no-such-model:1b", "Reply with exactly the word PONG.")

    # errors.mdx: 404 Not Found (model doesn't exist); body {"error": "..."}.
    assert reply.status_code == 404, f"expected 404, got {reply.status_code}: {reply.text}"
    body = reply.json()
    assert isinstance(body.get("error"), str) and body["error"], f"no error message: {body!r}"
