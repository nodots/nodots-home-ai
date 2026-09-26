"""Whisper, Piper and Ollama are published on 127.0.0.1 only.

Run on the stack host. Three checks per port:

- ``ss -ltnH`` shows the port listening on ``127.0.0.1`` and on nothing else
  (no ``0.0.0.0``, no ``[::]``);
- a TCP connect to each of the host's own non-loopback addresses (every
  ``ip -4 addr show scope global`` and ``ip -6 addr show scope global``
  address, discovered at run time because temporary IPv6 addresses rotate)
  is refused;
- a TCP connect to ``127.0.0.1`` succeeds.

This proves the binding, not the firewall: a connect from the host to one of
its own addresses travels over the loopback interface, where ufw's ``-i lo``
accept rule admits it, so ufw's LAN policy is never exercised. Whether another
machine on the LAN can reach the ports is probed from that machine.
"""

import errno
import ipaddress
import json
import socket
import subprocess

import pytest

PORTS = (10300, 10200, 11434)
LOOPBACK = "127.0.0.1"
CONNECT_TIMEOUT = 2.0


def _run(argv: list[str]) -> str:
    result = subprocess.run(argv, capture_output=True, text=True, check=False)
    assert result.returncode == 0, (
        f"{' '.join(argv)} exited {result.returncode}\nstderr:\n{result.stderr}"
    )
    return result.stdout


def _listen_hosts(ss_output: str, port: int) -> set[str]:
    """Local host parts of every listening socket on ``port``.

    ``ss -ltnH`` columns: State Recv-Q Send-Q Local:Port Peer:Port. The local
    host keeps its brackets (``[::]``) and any ``%iface`` suffix.
    """
    hosts = set()
    for line in ss_output.splitlines():
        fields = line.split()
        if len(fields) < 5:
            continue
        host, _, local_port = fields[3].rpartition(":")
        if local_port == str(port):
            hosts.add(host)
    return hosts


def _global_addresses(family: str) -> list[str]:
    """Every usable scope-global address of ``family`` (``-4`` or ``-6``) on this host.

    Tentative and dadfailed IPv6 addresses cannot be connected to yet (or ever),
    so a freshly rotated temporary address is left out rather than erroring.
    """
    data = json.loads(_run(["ip", "-j", family, "addr", "show", "scope", "global"]))
    addresses = [
        info["local"]
        for link in data
        for info in link.get("addr_info", [])
        if info.get("scope") == "global"
        and not info.get("tentative")
        and not info.get("dadfailed")
    ]
    for address in addresses:
        assert not ipaddress.ip_address(address).is_loopback, address
    return addresses


def _connect(host: str, port: int) -> str:
    """``connected``, ``refused`` or ``timeout``; any other error is raised."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(CONNECT_TIMEOUT)
        try:
            sock.connect((host, port))
        except ConnectionRefusedError:
            return "refused"
        except TimeoutError:
            return "timeout"
        except OSError as exc:
            if exc.errno == errno.ECONNREFUSED:
                return "refused"
            raise
    return "connected"


@pytest.fixture(scope="module")
def ss_output() -> str:
    output = _run(["ss", "-ltnH"])
    for port in PORTS:
        print(f"ss port {port}: {sorted(_listen_hosts(output, port))}")
    return output


@pytest.fixture(scope="module")
def own_addresses() -> list[str]:
    ipv4 = _global_addresses("-4")
    ipv6 = _global_addresses("-6")
    print(f"global IPv4: {ipv4}")
    print(f"global IPv6: {ipv6}")
    assert ipv4, "no scope-global IPv4 address; nothing to probe"
    assert ipv6, "no scope-global IPv6 address; nothing to probe"
    return ipv4 + ipv6


@pytest.mark.stack
@pytest.mark.parametrize("port", PORTS)
def test_listens_on_loopback_only(ss_output: str, port: int) -> None:
    hosts = _listen_hosts(ss_output, port)
    assert hosts == {LOOPBACK}, f"port {port} listens on {sorted(hosts)}"


@pytest.mark.stack
@pytest.mark.parametrize("port", PORTS)
def test_own_addresses_refused(own_addresses: list[str], port: int) -> None:
    outcomes = {address: _connect(address, port) for address in own_addresses}
    for address, outcome in outcomes.items():
        print(f"{address} port {port}: {outcome}")
    not_refused = {a: o for a, o in outcomes.items() if o != "refused"}
    assert not_refused == {}, f"port {port} not refused: {not_refused}"


@pytest.mark.stack
@pytest.mark.parametrize("port", PORTS)
def test_loopback_connects(port: int) -> None:
    outcome = _connect(LOOPBACK, port)
    print(f"{LOOPBACK} port {port}: {outcome}")
    assert outcome == "connected"
