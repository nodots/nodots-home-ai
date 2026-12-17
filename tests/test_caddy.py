"""Caddy serves Home Assistant over HTTPS with a certificate from its local CA.

Run on the stack host after ``make up`` and ``make ca``. Every TLS check uses a
context that trusts ``${HOME_AI_DATA}/caddy-root.crt`` and nothing else.

- Names in ``PROXY_HOSTS`` (``ha.home.arpa``) are not resolved through DNS or mDNS:
  the TCP connection goes to 127.0.0.1 while SNI, certificate verification and
  the ``Host`` header use the name.
- IP addresses in ``PROXY_HOSTS`` are connected to directly, so the LAN address
  is the destination. Python sends no SNI for an IP ``server_hostname`` and
  verifies it against the certificate's IP SANs.

A connection from the host to its own LAN address travels over the loopback
interface, so this proves Caddy's binding and certificate, not ufw.

No test holds the token in a plain local variable or prints it, and no test
prints ``docker compose config`` output. The ``PROXY_HOSTS`` entries are
printed: they are the addresses under test, not secrets.
"""

import asyncio
import http.client
import ipaddress
import json
import socket
import ssl
import subprocess
from pathlib import Path

import pytest
import requests
from helpers.env import require
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

REPO_ROOT = Path(__file__).resolve().parents[1]
LOOPBACK = "127.0.0.1"
HTTPS_PORT = 443
HTTP_PORT = 80
REDIRECT_PATH = "/lovelace/0?kiosk=1"
HA_DIRECT = f"http://{LOOPBACK}:8123/"
ROOT_CERT_NAME = "caddy-root.crt"
CONTAINER_ROOT_CERT = "/data/caddy/pki/authorities/local/root.crt"
CADDYFILE = "/etc/caddy/Caddyfile"
TIMEOUT = 10.0
HA_TITLE = b"<title>Home Assistant</title>"
MA_DIRECT_INFO = f"http://{LOOPBACK}:8095/info"


class _Secret:
    """Holds the token; ``repr`` and ``str`` never show it."""

    def __init__(self, value: str):
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "<redacted>"

    __str__ = __repr__


class CaddyTransportError(RuntimeError):
    """A WebSocket failure, raised without the chain that holds the auth message."""


def _run(argv: list[str]) -> str:
    result = subprocess.run(argv, cwd=REPO_ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"{argv[:3]} exited {result.returncode}; output withheld"
    return result.stdout


def _proxy_hosts(env) -> list[str]:
    return [host.strip() for host in require(env, "PROXY_HOSTS").split(",") if host.strip()]


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _destination(host: str) -> str:
    """Where the TCP connection goes: the address itself, or loopback for a name."""
    return host if _is_ip(host) else LOOPBACK


class _HTTPSConnection(http.client.HTTPSConnection):
    """HTTPS to ``host`` (SNI, verification, ``Host``) over TCP to ``destination``."""

    def __init__(
        self, host: str, destination: str, context: ssl.SSLContext, port: int = HTTPS_PORT
    ):
        super().__init__(host, port, timeout=TIMEOUT, context=context)
        self._destination = destination
        self._tls_context = context

    def connect(self) -> None:
        raw = socket.create_connection((self._destination, self.port), self.timeout)
        self.sock = self._tls_context.wrap_socket(raw, server_hostname=self.host)


def _https_get(
    host: str, path: str, context: ssl.SSLContext, port: int = HTTPS_PORT
) -> tuple[int, bytes]:
    connection = _HTTPSConnection(host, _destination(host), context, port)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def _listening(ss_argv: list[str], port: int) -> list[str]:
    """Local addresses of the sockets ``ss`` lists on ``port``."""
    found = []
    for line in _run(ss_argv).splitlines():
        fields = line.split()
        if len(fields) >= 5 and fields[3].rpartition(":")[2] == str(port):
            found.append(fields[3])
    return found


@pytest.fixture(scope="module")
def hosts(env) -> list[str]:
    found = _proxy_hosts(env)
    print(f"PROXY_HOSTS: {found}")
    assert any(_is_ip(h) for h in found), "PROXY_HOSTS names no IP address"
    assert any(not _is_ip(h) for h in found), "PROXY_HOSTS names no host name"
    return found


@pytest.fixture(scope="module")
def ma_hosts(env) -> list[tuple[str, int]]:
    """``MA_PROXY_HOSTS`` as (host, port); every entry names its port."""
    found = []
    for entry in require(env, "MA_PROXY_HOSTS").split(","):
        host, sep, port = entry.strip().rpartition(":")
        assert sep and port.isdigit(), f"MA_PROXY_HOSTS entry {entry.strip()!r} has no port"
        found.append((host, int(port)))
    print(f"MA_PROXY_HOSTS: {found}")
    return found


@pytest.fixture(scope="module")
def root_cert(data_root: Path) -> Path:
    path = data_root / ROOT_CERT_NAME
    assert path.is_file(), f"{path} is missing; run `make ca`"
    return path


@pytest.fixture(scope="module")
def pinned(root_cert: Path) -> ssl.SSLContext:
    """Trusts caddy-root.crt only: no system store is loaded."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(root_cert))
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    assert len(context.get_ca_certs()) == 1, "the pinned context holds more than caddy-root.crt"
    return context


@pytest.fixture(scope="module")
def ha_index() -> bytes:
    response = requests.get(HA_DIRECT, timeout=TIMEOUT)
    assert response.status_code == 200, f"{HA_DIRECT} returned {response.status_code}"
    assert HA_TITLE in response.content, f"{HA_DIRECT} is not HA's frontend"
    return response.content


@pytest.fixture(scope="module")
def token(env) -> _Secret:
    return _Secret(require(env, "HA_TOKEN"))


@pytest.mark.stack
def test_exported_root_is_the_running_ca(root_cert: Path) -> None:
    """``make ca`` exported the root Caddy signs with now, not a stale one."""
    in_container = _run(["docker", "exec", "caddy", "cat", CONTAINER_ROOT_CERT])
    assert in_container.startswith("-----BEGIN CERTIFICATE-----")
    assert root_cert.read_text() == in_container, f"{root_cert} differs; re-run `make ca`"


@pytest.mark.stack
def test_https_serves_ha_frontend(hosts: list[str], pinned: ssl.SSLContext, ha_index: bytes) -> None:
    for host in hosts:
        status, body = _https_get(host, "/", pinned)
        print(f"https://{host}/ via {_destination(host)}: {status}, {len(body)} bytes")
        assert status == 200, f"https://{host}/ returned {status}"
        assert body == ha_index, f"https://{host}/ is not HA's frontend"


@pytest.mark.stack
def test_verification_fails_without_the_ca(hosts: list[str]) -> None:
    """With the host's system trust store and not caddy-root.crt, verification fails.

    A refused connection raises ``ConnectionRefusedError`` and a name mismatch
    has another verify code, so neither passes this test.
    """
    system = ssl.create_default_context()
    for host in hosts:
        with pytest.raises(ssl.SSLCertVerificationError) as excinfo:
            _https_get(host, "/", system)
        print(f"https://{host}/ without the CA: {excinfo.value.verify_message}")
        assert excinfo.value.verify_code == 20, excinfo.value.verify_message  # unable to get local issuer


async def _auth(uri: str, destination: str, context: ssl.SSLContext, token: _Secret) -> str:
    async with connect(uri, ssl=context, host=destination, port=HTTPS_PORT, open_timeout=TIMEOUT) as ws:
        first = json.loads(await asyncio.wait_for(ws.recv(), TIMEOUT))
        assert first.get("type") == "auth_required", f"expected auth_required, got {first.get('type')!r}"
        await ws.send(json.dumps({"type": "auth", "access_token": token.reveal()}))
        reply = json.loads(await asyncio.wait_for(ws.recv(), TIMEOUT))
        return str(reply.get("type"))


@pytest.mark.stack
def test_wss_reaches_auth_ok(hosts: list[str], pinned: ssl.SSLContext, token: _Secret) -> None:
    for host in hosts:
        uri = f"wss://{host}/api/websocket"
        try:
            kind = asyncio.run(_auth(uri, _destination(host), pinned, token))
        except (OSError, WebSocketException) as err:
            raise CaddyTransportError(f"{uri}: {type(err).__name__}: {err}") from None
        print(f"{uri} via {_destination(host)}: {kind}")
        assert kind == "auth_ok", f"{uri}: expected auth_ok, got {kind!r}"


@pytest.mark.stack
def test_listens_on_tcp_443_and_80() -> None:
    tcp443 = _listening(["ss", "-ltnH"], 443)
    tcp80 = _listening(["ss", "-ltnH"], HTTP_PORT)
    tcp2019 = _listening(["ss", "-ltnH"], 2019)
    udp443 = _listening(["ss", "-lunH"], 443)
    print(f"tcp/443 {tcp443} tcp/80 {tcp80} tcp/2019 {tcp2019} udp/443 {udp443}")
    assert tcp443, "nothing listens on TCP 443"
    assert tcp80, "nothing listens on TCP 80 (HTTP-to-HTTPS redirects)"
    assert tcp2019 == [], "TCP 2019 is listening (admin API)"
    assert udp443 == [], "UDP 443 is listening (HTTP/3)"


def _http_get_no_redirect(host: str, path: str) -> tuple[int, str | None]:
    """Plain HTTP GET to port 80 of ``host`` (``Host`` header set), redirects not followed."""
    connection = http.client.HTTPConnection(host, HTTP_PORT, timeout=TIMEOUT)
    connection.sock = socket.create_connection((_destination(host), HTTP_PORT), TIMEOUT)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        response.read()
        return response.status, response.getheader("Location")
    finally:
        connection.close()


@pytest.mark.stack
def test_http_redirects_to_https(hosts: list[str]) -> None:
    """``http://<host><path>`` answers 308 to ``https://<host><path>`` for every PROXY_HOSTS entry."""
    for host in hosts:
        status, location = _http_get_no_redirect(host, REDIRECT_PATH)
        print(f"http://{host}{REDIRECT_PATH} via {_destination(host)}: {status} -> {location}")
        assert status == 308, f"http://{host}{REDIRECT_PATH}: expected 308, got {status}"
        assert location == f"https://{host}{REDIRECT_PATH}", (
            f"http://{host}{REDIRECT_PATH}: redirected to {location!r}"
        )


@pytest.mark.stack
def test_running_caddyfile_matches_compose(data_root: Path) -> None:
    """The container's Caddyfile is what ``docker compose config`` renders now.

    A difference means the inline config changed without the container being
    recreated (``docker compose up -d --force-recreate caddy``). Neither text
    is printed: the config holds resolved env-file values.
    """
    rendered = json.loads(
        _run(["docker", "compose", "--env-file", str(data_root / ".env"), "config", "--format", "json"])
    )
    source = [
        mount["source"]
        for mount in rendered["services"]["caddy"]["configs"]
        if mount["target"] == CADDYFILE
    ]
    assert len(source) == 1, f"caddy mounts {CADDYFILE} {len(source)} times"
    expected = rendered["configs"][source[0]]["content"].replace("$$", "$")
    running = _run(["docker", "exec", "caddy", "cat", CADDYFILE])
    expected_lines, running_lines = expected.splitlines(), running.splitlines()
    first_diff = next(
        (i + 1 for i, (a, b) in enumerate(zip(expected_lines, running_lines)) if a != b),
        None,
    )
    # A bare name, not the comparison: pytest's assertion rewriting would print both texts.
    same = running == expected
    assert same, (
        f"running Caddyfile differs from compose config: {len(running_lines)} vs "
        f"{len(expected_lines)} lines, first differing line {first_diff}; "
        f"recreate with `docker compose up -d --force-recreate caddy`"
    )


@pytest.mark.stack
def test_https_serves_music_assistant(
    ma_hosts: list[tuple[str, int]], pinned: ssl.SSLContext
) -> None:
    """Caddy proxies each MA_PROXY_HOSTS entry to Music Assistant: ``/info``
    through Caddy is the same server ``/info`` on 127.0.0.1:8095 describes."""
    direct = requests.get(MA_DIRECT_INFO, timeout=TIMEOUT)
    assert direct.status_code == 200, f"{MA_DIRECT_INFO} returned {direct.status_code}"
    server_id = direct.json()["server_id"]
    for host, port in ma_hosts:
        status, body = _https_get(host, "/info", pinned, port)
        print(f"https://{host}:{port}/info via {_destination(host)}: {status}")
        assert status == 200, f"https://{host}:{port}/info returned {status}"
        assert json.loads(body)["server_id"] == server_id, f"https://{host}:{port} is not this MA"
