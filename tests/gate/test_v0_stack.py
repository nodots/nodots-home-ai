"""V0 gate: four containers up, four ports answering, clean restart.

One ordered sequence against the host-wide singleton stack:

    make init -> make up -> readiness -> service assertions -> make down
    -> absence in `docker ps -a` -> make up -> readiness -> service assertions
    -> all four running -> HA wrote configuration.yaml under the data root

The stack is left running at the end; Phase 1 and Phase 2 depend on it.
Readiness is a bounded poll (containers download models and HA finishes its
first boot after `make up` returns). Once the deadline passes, every assertion
is made exactly once, with no retry.
"""

import asyncio
import json
import socket
import subprocess
import time
from pathlib import Path

import pytest
import requests
from wyoming.client import AsyncTcpClient
from wyoming.info import Describe, Info

REPO_ROOT = Path(__file__).resolve().parents[2]

HOST = "127.0.0.1"
HA_PORT = 8123
WHISPER_PORT = 10300
PIPER_PORT = 10200
OLLAMA_PORT = 11434
PORTS = (HA_PORT, WHISPER_PORT, PIPER_PORT, OLLAMA_PORT)

HA_URL = f"http://localhost:{HA_PORT}"
OLLAMA_URL = f"http://localhost:{OLLAMA_PORT}"

# Required, not expected: the expected set is every container_name in the compose config.
REQUIRED_CONTAINERS = {"homeassistant", "wyoming-whisper", "wyoming-piper", "ollama"}

FIRST_UP_TIMEOUT = 600
UP_TIMEOUT = 300
DOWN_TIMEOUT = 300
READINESS_TIMEOUT = 300
POLL_INTERVAL = 5
HTTP_TIMEOUT = 10
WYOMING_TIMEOUT = 10


def log(message: str) -> None:
    print(f"[v0-gate] {message}", flush=True)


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


def tcp_connects(port: int) -> bool:
    try:
        with socket.create_connection((HOST, port), timeout=HTTP_TIMEOUT):
            return True
    except OSError:
        return False


async def _describe(port: int) -> Info:
    client = AsyncTcpClient(
        HOST, port, connect_timeout=WYOMING_TIMEOUT, read_timeout=WYOMING_TIMEOUT
    )
    async with client:
        await client.write_event(Describe().event())
        while True:
            event = await client.read_event()
            if event is None:
                raise ConnectionError(f"{HOST}:{port} closed before sending info")
            if Info.is_type(event.type):
                return Info.from_event(event)


def describe(port: int) -> Info:
    return asyncio.run(_describe(port))


def readiness_probe() -> dict[str, str]:
    """Return {probe: reason} for every probe not yet satisfied; empty when ready."""
    pending: dict[str, str] = {}
    for port in PORTS:
        if not tcp_connects(port):
            pending[f"tcp:{port}"] = "connect refused or timed out"
    for name, url in (("ha:/", f"{HA_URL}/"), ("ollama:/api/tags", f"{OLLAMA_URL}/api/tags")):
        try:
            status = requests.get(url, timeout=HTTP_TIMEOUT).status_code
            if status != 200:
                pending[name] = f"status {status}"
        except requests.RequestException as error:
            pending[name] = repr(error)
    for name, port in (("wyoming:whisper", WHISPER_PORT), ("wyoming:piper", PIPER_PORT)):
        try:
            describe(port)
        except (OSError, asyncio.TimeoutError, ConnectionError) as error:
            pending[name] = repr(error)
    return pending


def wait_ready(phase: str) -> float:
    started = time.monotonic()
    deadline = started + READINESS_TIMEOUT
    pending = readiness_probe()
    while pending and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL)
        pending = readiness_probe()
    elapsed = time.monotonic() - started
    log(f"{phase}: readiness {'reached' if not pending else 'NOT reached'} "
        f"in {elapsed:.1f}s; pending={pending}")
    assert not pending, (
        f"{phase}: stack not ready within {READINESS_TIMEOUT}s: {pending}"
    )
    return elapsed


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
    """`docker compose --env-file <data root>/.env ps --all --format json` as {name: state}.

    `--all` includes stopped containers, so an exited service is reported with
    its state instead of disappearing from the list.
    """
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


def assert_all_running(data_root: Path, containers: set[str], phase: str) -> None:
    states = compose_ps(data_root)
    log(f"{phase}: compose ps states={states}")
    assert set(states) == containers, (
        f"{phase}: compose ps lists {sorted(states)}, expected exactly {sorted(containers)}"
    )
    not_running = {name: state for name, state in states.items() if state != "running"}
    assert not not_running, f"{phase}: containers not running: {not_running}"


def assert_services(phase: str) -> None:
    for port in PORTS:
        assert tcp_connects(port), f"{phase}: TCP connect to {HOST}:{port} failed"

    # Recorded, not asserted: the raw response to GET / before any redirect.
    raw = requests.get(f"{HA_URL}/", timeout=HTTP_TIMEOUT, allow_redirects=False)
    log(f"{phase}: raw GET / status={raw.status_code} "
        f"Location={raw.headers.get('Location')!r}")

    # GET / (no redirect-following) is either 200, or 302 to exactly
    # /onboarding.html (HA not yet onboarded) and that page answers 200.
    if raw.status_code == 200:
        log(f"{phase}: GET / branch=200")
    else:
        assert raw.status_code == 302, (
            f"{phase}: GET / returned {raw.status_code}, expected 200 or 302"
        )
        location = raw.headers.get("Location")
        assert location == "/onboarding.html", (
            f"{phase}: GET / 302 Location={location!r}, expected '/onboarding.html'"
        )
        onboarding = requests.get(
            f"{HA_URL}/onboarding.html", timeout=HTTP_TIMEOUT, allow_redirects=False
        )
        assert onboarding.status_code == 200, (
            f"{phase}: GET /onboarding.html returned {onboarding.status_code}"
        )
        log(f"{phase}: GET / branch=302->/onboarding.html (onboarding 200)")

    # The negative case: the API is up and refuses an unauthenticated caller.
    api = requests.get(f"{HA_URL}/api/", timeout=HTTP_TIMEOUT, allow_redirects=False)
    assert api.status_code == 401, (
        f"{phase}: GET /api/ without a token returned {api.status_code}, expected 401"
    )

    whisper = describe(WHISPER_PORT)
    assert whisper.asr, f"{phase}: Whisper info has an empty asr list: {whisper}"
    piper = describe(PIPER_PORT)
    assert piper.tts, f"{phase}: Piper info has an empty tts list: {piper}"
    log(f"{phase}: whisper asr={[p.name for p in whisper.asr]} "
        f"piper tts={[p.name for p in piper.tts]}")

    tags = requests.get(f"{OLLAMA_URL}/api/tags", timeout=HTTP_TIMEOUT)
    assert tags.status_code == 200, f"{phase}: GET /api/tags returned {tags.status_code}"
    body = tags.json()
    assert isinstance(body, dict) and "models" in body, (
        f"{phase}: /api/tags JSON has no 'models' key: {body!r}"
    )


def docker_ps_all_names() -> set[str]:
    result = run(["docker", "ps", "-a", "--format", "{{.Names}}"], timeout=60)
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


@pytest.mark.gate
@pytest.mark.stack
def test_v0_stack_up_down_up(data_root: Path) -> None:
    gate_started = time.monotonic()
    log(f"data root {data_root}")

    elapsed = make("init", timeout=60)
    log(f"phase make init: {elapsed:.1f}s")
    assert (data_root / ".env").is_file(), f"make init did not write {data_root / '.env'}"
    containers = compose_containers(data_root)

    elapsed = make("up", timeout=FIRST_UP_TIMEOUT)
    log(f"phase first make up: {elapsed:.1f}s")
    elapsed = wait_ready("first start")
    log(f"phase first readiness: {elapsed:.1f}s")

    assert_all_running(data_root, containers, "first start")
    assert_services("first start")

    elapsed = make("down", timeout=DOWN_TIMEOUT)
    log(f"phase make down: {elapsed:.1f}s")
    present = docker_ps_all_names() & containers
    assert not present, f"after make down, docker ps -a still lists {sorted(present)}"

    elapsed = make("up", timeout=UP_TIMEOUT)
    log(f"phase second make up: {elapsed:.1f}s")
    elapsed = wait_ready("second start")
    log(f"phase second readiness: {elapsed:.1f}s")

    assert_all_running(data_root, containers, "second start")
    assert_services("second start")

    configuration = data_root / "homeassistant" / "configuration.yaml"
    assert configuration.is_file(), f"{configuration} does not exist after restart"
    log(f"{configuration} exists")

    log(f"gate total: {time.monotonic() - gate_started:.1f}s; stack left running")
