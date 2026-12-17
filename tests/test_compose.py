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
    "PROXY_HOSTS",
    "MA_PROXY_HOSTS",
    "MDNS_ALIAS",
    "MDNS_ALIAS_ADDRESS",
)

# Compose resolves these from the shell as well; cleared for the same reason.
COMPOSE_SHELL_KEYS = ("COMPOSE_PROJECT_NAME", "COMPOSE_FILE", "COMPOSE_ENV_FILES")

SERVICES = {
    "homeassistant": "homeassistant",
    "whisper": "wyoming-whisper",
    "piper": "wyoming-piper",
    "ollama": "ollama",
    "caddy": "caddy",
    "music-assistant": "music-assistant",
    "esphome": "esphome",
    "mdns-alias": "mdns-alias",
}

# Services that keep no state, hence no bind mount under the data root.
STATELESS_SERVICES = {"mdns-alias"}

# Host paths the doc mounts verbatim; the only bind sources allowed outside
# the data root.
DOC_HOST_BINDS = {"/etc/localtime", "/run/dbus"}

# Bind sources under the data root that are not named after a service.
# `music` is the library Music Assistant reads; it is filled by rclone from
# the Google Drive backup, not by any container.
SHARED_DATA_DIRS = {"music"}

MUSIC_ASSISTANT_IMAGE = "ghcr.io/music-assistant/server:2.10.14"
ESPHOME_IMAGE = "ghcr.io/esphome/esphome:2026.10.2"
ZEROCONF_VERSION = "0.154.0"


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


def test_services_and_container_names(config: dict) -> None:
    assert config["name"] == "home-ai"
    assert set(config["services"]) == set(SERVICES)
    for service, container_name in SERVICES.items():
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
        if service_name in STATELESS_SERVICES:
            assert not sources, f"{service_name}: stateless, but binds {sources}"
            continue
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
    expected = {
        str(data_root / name)
        for name in (set(SERVICES) - STATELESS_SERVICES) | SHARED_DATA_DIRS
    }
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


CADDYFILE_TARGET = "/etc/caddy/Caddyfile"


def caddyfile(config: dict) -> str:
    """The inline Caddyfile as Caddy reads it: Compose renders a literal ``$`` as ``$$``."""
    mounts = config["services"]["caddy"].get("configs", [])
    sources = [m["source"] for m in mounts if m.get("target") == CADDYFILE_TARGET]
    assert len(sources) == 1, f"caddy mounts {CADDYFILE_TARGET} {len(sources)} times"
    top_level = config["configs"][sources[0]]
    assert "content" in top_level and "file" not in top_level, (
        f"config {sources[0]} is not inline content: keys {sorted(top_level)}"
    )
    return top_level["content"].replace("$$", "$")


def test_caddy_service(config: dict, data_root: Path) -> None:
    caddy = config["services"]["caddy"]
    assert caddy["image"] == "caddy:2.11.4"
    assert caddy["network_mode"] == "host"
    assert caddy["restart"] == "unless-stopped"
    assert "ports" not in caddy, "host networking publishes no ports"
    binds = {(v["source"], v["target"]) for v in caddy["volumes"] if v["type"] == "bind"}
    assert binds == {(str(data_root / "caddy"), "/data")}


def test_caddyfile_keeps_http_redirects(config: dict) -> None:
    """Caddy's automatic HTTP-to-HTTPS redirects stay on, so a bare ``ha.local`` reaches HTTPS."""
    assert "disable_redirects" not in caddyfile(config), "the Caddyfile turns off HTTP redirects"


def test_caddyfile_inline(config: dict) -> None:
    lines = [line.strip() for line in caddyfile(config).splitlines()]
    for directive in (
        "admin off",
        "skip_install_trust",
        "protocols h1 h2",
        "tls internal",
        "reverse_proxy 127.0.0.1:8123",
        "reverse_proxy 127.0.0.1:8095",
    ):
        assert directive in lines, f"Caddyfile lacks the line {directive!r}"


def test_caddyfile_site_is_proxy_hosts(config: dict) -> None:
    """The site address is PROXY_HOSTS verbatim, interpolated by Compose."""
    expected = example_values()["PROXY_HOSTS"]
    lines = [line.strip() for line in caddyfile(config).splitlines()]
    assert f"{expected} {{" in lines, "Caddyfile has no site block for PROXY_HOSTS"


def test_music_assistant_service(config: dict, data_root: Path) -> None:
    """Music Assistant per music-assistant.io/installation: host network (player
    discovery and streaming need it), state in /data, the library read-only."""
    service = config["services"]["music-assistant"]
    assert service["image"] == MUSIC_ASSISTANT_IMAGE
    assert service["network_mode"] == "host"
    assert service["restart"] == "unless-stopped"
    assert "ports" not in service, "host networking publishes no ports"
    assert "privileged" not in service and "cap_add" not in service, (
        "the library is a local bind mount; MA mounts no share itself"
    )
    binds = {
        (v["source"], v["target"], bool(v.get("read_only")))
        for v in service["volumes"]
        if v["type"] == "bind"
    }
    assert binds == {
        (str(data_root / "music-assistant"), "/data", False),
        (str(data_root / "music"), "/media/music", True),
    }


def test_caddyfile_site_is_ma_proxy_hosts(config: dict) -> None:
    """Music Assistant's site address is MA_PROXY_HOSTS verbatim, and that block
    proxies to MA on 8095, not to Home Assistant."""
    expected = example_values()["MA_PROXY_HOSTS"]
    lines = [line.strip() for line in caddyfile(config).splitlines()]
    opener = f"{expected} {{"
    assert opener in lines, "Caddyfile has no site block for MA_PROXY_HOSTS"
    block = lines[lines.index(opener) + 1 : lines.index("}", lines.index(opener))]
    assert block == ["tls internal", "reverse_proxy 127.0.0.1:8095"], block


def test_ma_proxy_hosts_example_uses_port_8443() -> None:
    """Every MA_PROXY_HOSTS entry is a PROXY_HOSTS entry on 8443, so it reuses
    the names (and the ha.local mDNS alias) HA is already served on."""
    values = example_values()
    ha_hosts = [h.strip() for h in values["PROXY_HOSTS"].split(",")]
    ma_hosts = [h.strip() for h in values["MA_PROXY_HOSTS"].split(",")]
    assert ma_hosts == [f"{h}:8443" for h in ha_hosts], ma_hosts


def test_esphome_service(config: dict, data_root: Path) -> None:
    """ESPHome Device Builder per esphome.io/guides/installing_esphome: host
    network (mDNS discovery and OTA uploads to devices), configs in /config."""
    service = config["services"]["esphome"]
    assert service["image"] == ESPHOME_IMAGE
    assert service["network_mode"] == "host"
    assert service["restart"] == "unless-stopped"
    assert "ports" not in service, "host networking publishes no ports"
    assert "privileged" not in service, "OTA over the network needs no device access"
    binds = {(v["source"], v["target"]) for v in service["volumes"] if v["type"] == "bind"}
    assert binds == {(str(data_root / "esphome"), "/config")}


def test_mdns_alias_service(config: dict) -> None:
    """Host network (mDNS is link-local multicast on UDP 5353), the alias and
    address from the env file, the script from the inline config, zeroconf
    pinned in the inline Dockerfile and in the image tag."""
    values = example_values()
    service = config["services"]["mdns-alias"]
    assert service["network_mode"] == "host"
    assert service["restart"] == "unless-stopped"
    assert "ports" not in service, "host networking publishes no ports"
    assert "privileged" not in service
    assert service["environment"] == {
        "MDNS_ALIAS": values["MDNS_ALIAS"],
        "MDNS_ALIAS_ADDRESS": values["MDNS_ALIAS_ADDRESS"],
    }
    assert service["image"] == f"home-ai/mdns-alias:zeroconf-{ZEROCONF_VERSION}"
    assert f"zeroconf=={ZEROCONF_VERSION}" in service["build"]["dockerfile_inline"]
    assert service["configs"] == [{"source": "mdns_alias", "target": "/mdns_alias.py"}]
    assert service["command"] == ["python", "/mdns_alias.py"]
    script = config["configs"]["mdns_alias"]["content"]
    assert 'os.environ["MDNS_ALIAS"]' in script
    assert 'os.environ["MDNS_ALIAS_ADDRESS"]' in script


def test_mdns_alias_example_is_a_proxy_host() -> None:
    """Caddy holds a certificate only for PROXY_HOSTS entries; an alias it does
    not list would resolve and then fail the TLS handshake."""
    values = example_values()
    ha_hosts = [h.strip() for h in values["PROXY_HOSTS"].split(",")]
    assert values["MDNS_ALIAS"] in ha_hosts
    assert values["MDNS_ALIAS_ADDRESS"] in ha_hosts
    assert values["MDNS_ALIAS"].endswith(".local")


def test_dns_name_example_is_a_proxy_host() -> None:
    """ha.home.arpa is an A record on the UniFi router's DNS (RFC 8375 name);
    Caddy needs it in PROXY_HOSTS, and in MA_PROXY_HOSTS on 8443, to hold a
    certificate for it."""
    values = example_values()
    ha_hosts = [h.strip() for h in values["PROXY_HOSTS"].split(",")]
    assert "ha.home.arpa" in ha_hosts, ha_hosts
