"""V2 gate: the Ollama model survives a stack restart; an unknown model is rejected.

One ordered sequence against the host-wide singleton stack:

    model listed in /api/tags -> record ollama StartedAt -> make down
    -> make up -> :11434 readiness -> StartedAt changed -> model still listed
    (no pull anywhere in this file) -> one generate from the cold container
    -> ${HOME_AI_DATA}/ollama/models holds files -> unknown model is a 4xx
    with an `error` body -> all four containers running and HA answering

The stack is left running at the end; Phase 3 depends on it. The model must
already be present before the gate starts (H2.1 pulled it). This gate never
pulls: the model being listed after the restart is the persistence proof.
Readiness is a bounded poll; once it is reached every assertion is made once.
"""

import json
import subprocess
import time
from pathlib import Path

import pytest
import requests
from helpers.env import Env, require

REPO_ROOT = Path(__file__).resolve().parents[2]

HA_URL = "http://localhost:8123"
# Required, not expected: the expected set is every container_name in the compose config.
REQUIRED_CONTAINERS = {"homeassistant", "wyoming-whisper", "wyoming-piper", "ollama"}
OLLAMA_CONTAINER = "ollama"
UNKNOWN_MODEL = "no-such-model:1b"

UP_TIMEOUT = 300
DOWN_TIMEOUT = 300
READINESS_TIMEOUT = 300
POLL_INTERVAL = 5
HTTP_TIMEOUT = 10
# CPU-only host: the first generate after a restart loads the model from disk.
# No latency assertion.
GENERATE_TIMEOUT = 180


def log(message: str) -> None:
    print(f"[v2-gate] {message}", flush=True)


def run(command: list[str], timeout: float) -> subprocess.CompletedProcess:
    """Run a command from the repo root; fail the gate on a non-zero exit."""
    started = time.monotonic()
    result = subprocess.run(
        command,
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    elapsed = time.monotonic() - started
    log(f"{' '.join(command)} exited {result.returncode} in {elapsed:.1f}s")
    assert result.returncode == 0, (
        f"{command} exited {result.returncode}\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    return result


def make(target: str, timeout: float) -> float:
    started = time.monotonic()
    run(["make", target], timeout)
    return time.monotonic() - started


def started_at() -> str:
    result = run(
        ["docker", "inspect", "--format", "{{.State.StartedAt}}", OLLAMA_CONTAINER],
        timeout=60,
    )
    value = result.stdout.strip()
    assert value, f"docker inspect returned an empty StartedAt for {OLLAMA_CONTAINER}"
    return value


def tags_entry(url: str, model: str, phase: str) -> dict:
    """GET /api/tags and return the entry for ``model``; fail if it is absent."""
    tags = requests.get(f"{url}/api/tags", timeout=HTTP_TIMEOUT)
    assert tags.status_code == 200, (
        f"{phase}: GET /api/tags returned {tags.status_code}: {tags.text}"
    )
    models = tags.json()["models"]
    names = [entry["name"] for entry in models]
    log(f"{phase}: /api/tags models={names}")
    matches = [entry for entry in models if entry["name"] == model]
    assert matches, f"{phase}: {model} not in /api/tags models {names}"
    entry = matches[0]
    log(f"{phase}: {model} digest={entry.get('digest')} size={entry.get('size')} "
        f"modified_at={entry.get('modified_at')}")
    return entry


def ollama_pending(url: str) -> str | None:
    try:
        status = requests.get(f"{url}/api/tags", timeout=HTTP_TIMEOUT).status_code
    except requests.RequestException as error:
        return repr(error)
    return None if status == 200 else f"status {status}"


def compose_containers(data_root: Path) -> set[str]:
    """Every service's container_name from `docker compose --env-file <data root>/.env config`.

    The config holds resolved .env values, so its output is never logged or put
    in a failure message. A service without container_name fails the gate, and
    so does a derived set that lacks any of REQUIRED_CONTAINERS.
    """
    result = subprocess.run(
        [
            "docker", "compose", "--env-file", str(data_root / ".env"),
            "config", "--format", "json",
        ],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    code = result.returncode
    log(f"docker compose config exited {code}")
    assert code == 0, f"docker compose config exited {code}; output withheld (resolved .env values)"
    services = json.loads(result.stdout)["services"]
    missing = sorted(name for name, service in services.items() if not service.get("container_name"))
    assert not missing, f"compose services without container_name: {missing}"
    containers = {service["container_name"] for service in services.values()}
    absent = sorted(REQUIRED_CONTAINERS - containers)
    assert not absent, (
        f"compose config lacks required containers {absent}; derived {sorted(containers)}"
    )
    log(f"expected containers from compose config: {sorted(containers)}")
    return containers


def compose_ps(data_root: Path) -> dict[str, str]:
    """`docker compose --env-file <data root>/.env ps --all --format json` as {name: state}."""
    result = run(
        [
            "docker", "compose", "--env-file", str(data_root / ".env"),
            "ps", "--all", "--format", "json",
        ],
        timeout=60,
    )
    text = result.stdout.strip()
    if text.startswith("["):
        rows = json.loads(text)
    else:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    return {row["Name"]: row["State"] for row in rows}


def stack_pending(data_root: Path, containers: set[str]) -> dict[str, str]:
    """Return {probe: reason} for the final all-four-running and HA check."""
    pending: dict[str, str] = {}
    states = compose_ps(data_root)
    if set(states) != containers:
        pending["compose:names"] = f"{sorted(states)}"
    for name, state in states.items():
        if state != "running":
            pending[f"compose:{name}"] = state
    try:
        status = requests.get(
            f"{HA_URL}/", timeout=HTTP_TIMEOUT, allow_redirects=False
        ).status_code
        if status != 200:
            pending["ha:/"] = f"status {status}"
    except requests.RequestException as error:
        pending["ha:/"] = repr(error)
    return pending


def wait_for(phase: str, probe) -> float:
    started = time.monotonic()
    deadline = started + READINESS_TIMEOUT
    pending = probe()
    while pending and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL)
        pending = probe()
    elapsed = time.monotonic() - started
    log(f"{phase}: {'reached' if not pending else 'NOT reached'} in {elapsed:.1f}s; "
        f"pending={pending}")
    assert not pending, f"{phase}: not reached within {READINESS_TIMEOUT}s: {pending}"
    return elapsed


def generate(url: str, model: str) -> requests.Response:
    return requests.post(
        f"{url}/api/generate",
        json={
            "model": model,
            "prompt": "Reply with exactly the word PONG.",
            "stream": False,
            "think": False,
            "options": {"num_predict": 8},
        },
        timeout=GENERATE_TIMEOUT,
    )


@pytest.mark.gate
@pytest.mark.stack
def test_v2_ollama_model_persists_across_restart(env: Env) -> None:
    gate_started = time.monotonic()
    url = require(env, "OLLAMA_URL")
    model = require(env, "OLLAMA_MODEL")
    home_ai_data = Path(require(env, "HOME_AI_DATA"))
    log(f"HOME_AI_DATA={home_ai_data} OLLAMA_URL={url} OLLAMA_MODEL={model}")
    containers = compose_containers(home_ai_data)

    # 1. Model listed before the restart; record the container start time.
    phase_started = time.monotonic()
    before = tags_entry(url, model, "before restart")
    started_before = started_at()
    log(f"StartedAt before: {started_before}")
    log(f"phase pre-restart checks: {time.monotonic() - phase_started:.1f}s")

    # 2. Restart the stack inside the gate.
    elapsed = make("down", timeout=DOWN_TIMEOUT)
    log(f"phase make down: {elapsed:.1f}s")
    elapsed = make("up", timeout=UP_TIMEOUT)
    log(f"phase make up: {elapsed:.1f}s")
    elapsed = wait_for("ollama :11434 readiness", lambda: ollama_pending(url))
    log(f"phase ollama readiness: {elapsed:.1f}s")

    # 3. The container really restarted.
    started_after = started_at()
    log(f"StartedAt after: {started_after}")
    assert started_after != started_before, (
        f"ollama StartedAt unchanged across make down/up: {started_before}"
    )

    # 4. Model still listed, with no pull in between (this file never pulls).
    after = tags_entry(url, model, "after restart")
    assert after.get("digest") == before.get("digest"), (
        f"{model} digest changed across restart: {before.get('digest')} -> "
        f"{after.get('digest')}"
    )
    assert after.get("modified_at") == before.get("modified_at"), (
        f"{model} modified_at changed across restart: {before.get('modified_at')} -> "
        f"{after.get('modified_at')}"
    )

    # 5. One generate from the cold container.
    phase_started = time.monotonic()
    reply = generate(url, model)
    elapsed = time.monotonic() - phase_started
    log(f"phase generate: {elapsed:.1f}s status={reply.status_code}")
    assert reply.status_code == 200, (
        f"/api/generate returned {reply.status_code}: {reply.text}"
    )
    body = reply.json()
    log(f"generate response={body.get('response')!r} done={body.get('done')!r} "
        f"done_reason={body.get('done_reason')!r}")
    assert body.get("done") is True, f"done is not true: {body!r}"
    response = body.get("response")
    assert isinstance(response, str) and response.strip(), (
        f"generate response is empty: {body!r}"
    )

    # 6. The model data is on the host, under the bind-mounted data root.
    models_dir = home_ai_data / "ollama" / "models"
    files = [path for path in models_dir.rglob("*") if path.is_file()]
    log(f"{models_dir}: {len(files)} files, {sum(p.stat().st_size for p in files)} bytes")
    assert files, f"{models_dir} contains no files"

    # 7. An unknown model is rejected with a 4xx and an error body.
    phase_started = time.monotonic()
    rejected = generate(url, UNKNOWN_MODEL)
    log(f"phase unknown model: {time.monotonic() - phase_started:.1f}s "
        f"status={rejected.status_code} body={rejected.text!r}")
    assert 400 <= rejected.status_code < 500, (
        f"unknown model returned {rejected.status_code}, expected 4xx: {rejected.text}"
    )
    error_body = rejected.json()
    assert isinstance(error_body.get("error"), str) and error_body["error"], (
        f"unknown model response has no error message: {error_body!r}"
    )

    # 8. Leave the whole stack running and HA answering.
    elapsed = wait_for(
        "all four running and HA :8123 answering",
        lambda: stack_pending(home_ai_data, containers),
    )
    log(f"phase final stack readiness: {elapsed:.1f}s")

    log(f"gate total: {time.monotonic() - gate_started:.1f}s; stack left running")
