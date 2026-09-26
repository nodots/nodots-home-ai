"""Static checks of compose.yaml through `docker compose config`.

No Docker daemon is needed: every subprocess runs with
DOCKER_HOST=unix:///nonexistent so a test that quietly needed one would fail.
The env file handed to Compose is built from .env.example with HOME_AI_DATA
pointed at a temporary directory; nothing here reads the operator's .env.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = REPO_ROOT / "compose.yaml"
ENV_EXAMPLE = REPO_ROOT / ".env.example"

# Every key compose.yaml interpolates with the `:?` form. Removed from the
# subprocess environment so the shell cannot mask a gap in the env file
# (Compose precedence: shell > env-file).
REQUIRED_KEYS = (
    "HOME_AI_DATA",
    "TZ",
    "WHISPER_STT_LIBRARY",
    "WHISPER_MODEL",
    "PIPER_VOICE",
)

# Compose resolves these from the shell as well; cleared for the same reason.
COMPOSE_SHELL_KEYS = ("COMPOSE_PROJECT_NAME", "COMPOSE_FILE", "COMPOSE_ENV_FILES")

DOC_SERVICES = {
    "homeassistant": "homeassistant",
    "whisper": "wyoming-whisper",
    "piper": "wyoming-piper",
    "ollama": "ollama",
}

# Host paths the doc mounts verbatim; the only bind sources allowed outside
# the data root.
DOC_HOST_BINDS = {"/etc/localtime", "/run/dbus"}


def write_env(directory: Path, data_root: Path, drop: str | None = None) -> Path:
    """Copy .env.example into `directory`, rewriting HOME_AI_DATA to `data_root`.

    `drop` removes one key entirely, to prove the `:?` interpolation guards it.
    """
    lines = []
    for line in ENV_EXAMPLE.read_text().splitlines():
        key = line.split("=", 1)[0]
        if line.startswith("#") or "=" not in line:
            lines.append(line)
        elif key == drop:
            continue
        elif key == "HOME_AI_DATA":
            lines.append(f"HOME_AI_DATA={data_root}")
        else:
            lines.append(line)
    env_file = directory / ".env"
    env_file.write_text("\n".join(lines) + "\n")
    return env_file


def run_config(env_file: Path) -> subprocess.CompletedProcess[str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in REQUIRED_KEYS and k not in COMPOSE_SHELL_KEYS
    }
    env["DOCKER_HOST"] = "unix:///nonexistent"
    return subprocess.run(
        [
            "docker",
            "compose",
            "--project-directory",
            str(REPO_ROOT),
            "--file",
            str(COMPOSE_FILE),
            "--env-file",
            str(env_file),
            "config",
            "--format",
            "json",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def example_values() -> dict[str, str]:
    """``KEY=VALUE`` assignments in .env.example, split on the first ``=``."""
    return dict(
        line.split("=", 1)
        for line in ENV_EXAMPLE.read_text().splitlines()
        if line and not line.startswith("#") and "=" in line
    )


@pytest.fixture(scope="module")
def data_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("home-ai-data")


@pytest.fixture(scope="module")
def config(tmp_path_factory: pytest.TempPathFactory, data_root: Path) -> dict:
    env_file = write_env(tmp_path_factory.mktemp("env"), data_root)
    result = run_config(env_file)
    assert result.returncode == 0, (
        f"docker compose config exited {result.returncode}\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    return json.loads(result.stdout)


def bind_sources(service: dict) -> list[str]:
    return [v["source"] for v in service.get("volumes", []) if v["type"] == "bind"]


def published_ports(service: dict) -> set[tuple[str, int]]:
    return {(p["published"], p["target"]) for p in service.get("ports", [])}


def test_four_services_named_as_doc(config: dict) -> None:
    assert config["name"] == "home-ai"
    assert set(config["services"]) == set(DOC_SERVICES)
    for service, container_name in DOC_SERVICES.items():
        assert config["services"][service]["container_name"] == container_name


def test_ports_and_host_network(config: dict) -> None:
    services = config["services"]
    assert published_ports(services["whisper"]) == {("10300", 10300)}
    assert published_ports(services["piper"]) == {("10200", 10200)}
    assert published_ports(services["ollama"]) == {("11434", 11434)}

    homeassistant = services["homeassistant"]
    assert homeassistant["network_mode"] == "host"
    assert homeassistant["privileged"] is True
    assert "ports" not in homeassistant, "host networking publishes no ports"


@pytest.mark.parametrize("service", ["whisper", "piper", "ollama"])
def test_ports_published_on_loopback_only(config: dict, service: str) -> None:
    """Home Assistant (host network) and the tests reach these at 127.0.0.1;
    any other host_ip, or none (0.0.0.0 and [::]), opens them to the LAN."""
    host_ips = [p.get("host_ip") for p in config["services"][service]["ports"]]
    assert host_ips == ["127.0.0.1"], f"{service} host_ip: {host_ips}"


def test_volumes_under_data_root(config: dict, data_root: Path) -> None:
    prefix = str(data_root) + os.sep
    seen_under_root = set()
    for service_name, service in config["services"].items():
        sources = bind_sources(service)
        assert sources, f"{service_name} has no bind mounts"
        for source in sources:
            assert not source.startswith("."), f"{service_name}: relative bind {source}"
            if source.startswith(prefix):
                seen_under_root.add(source)
            else:
                assert source in DOC_HOST_BINDS, (
                    f"{service_name}: bind {source} is outside HOME_AI_DATA "
                    f"and is not a doc host path"
                )
    expected = {str(data_root / name) for name in DOC_SERVICES}
    assert seen_under_root == expected


def test_whisper_command_from_env(config: dict) -> None:
    values = example_values()
    command = config["services"]["whisper"]["command"]
    print(f"whisper command: {command}")
    assert command == [
        "--stt-library",
        values["WHISPER_STT_LIBRARY"],
        "--model",
        values["WHISPER_MODEL"],
        "--language",
        "en",
    ]


@pytest.mark.parametrize("missing", REQUIRED_KEYS)
def test_missing_env_fails_loudly(
    tmp_path: Path, data_root: Path, missing: str
) -> None:
    env_file = write_env(tmp_path, data_root, drop=missing)
    assignments = [
        line
        for line in env_file.read_text().splitlines()
        if line.startswith(f"{missing}=")
    ]
    assert assignments == [], f"{missing} still assigned in env file: {assignments}"
    result = run_config(env_file)
    assert result.returncode != 0, (
        f"config succeeded without {missing}\nstdout:\n{result.stdout}"
    )
    assert missing in result.stderr, f"stderr does not name {missing}:\n{result.stderr}"
