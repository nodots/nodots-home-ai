"""The HA host answers mDNS queries for its alias (``ha.local``) itself.

The query is a legacy query (RFC 6762 section 6.7): sent from an ephemeral
port to 224.0.0.251:5353 on the HA host's interface, so each responder replies
by unicast to that port, from its own address. The test passes only on a reply
from ``MDNS_ALIAS_ADDRESS`` carrying an A record for ``MDNS_ALIAS`` at that
address; another LAN host publishing the same name does not count.

A query sent by unicast to the host's 5353 does not work: Home Assistant, Music
Assistant, ESPHome and the alias each bind 5353 with SO_REUSEPORT, and Linux
hands a unicast datagram to one of those sockets only. Multicast reaches all.
"""

import ipaddress
import os
import socket
import struct
import time

import pytest

MDNS_GROUP = "224.0.0.251"
MDNS_PORT = 5353
TYPE_A = 1
CLASS_IN = 1
WAIT_S = 3


def encode_name(name: str) -> bytes:
    labels = name.rstrip(".").split(".")
    return b"".join(bytes([len(label)]) + label.encode() for label in labels) + b"\x00"


def skip_name(packet: bytes, offset: int) -> int:
    """Offset just past the (possibly compressed) name at ``offset``."""
    while True:
        length = packet[offset]
        if length == 0:
            return offset + 1
        if length & 0xC0 == 0xC0:
            return offset + 2
        offset += 1 + length


def read_name(packet: bytes, offset: int) -> str:
    labels = []
    while True:
        length = packet[offset]
        if length == 0:
            return ".".join(labels)
        if length & 0xC0 == 0xC0:
            offset = struct.unpack("!H", packet[offset : offset + 2])[0] & 0x3FFF
            continue
        labels.append(packet[offset + 1 : offset + 1 + length].decode())
        offset += 1 + length


def a_records(packet: bytes) -> list[tuple[str, str]]:
    """(name, address) for every A record in the answer section."""
    _id, _flags, qdcount, ancount = struct.unpack("!HHHH", packet[:8])
    offset = 12
    for _ in range(qdcount):
        offset = skip_name(packet, offset) + 4
    records = []
    for _ in range(ancount):
        name = read_name(packet, offset)
        offset = skip_name(packet, offset)
        rtype, rclass, _ttl, rdlength = struct.unpack("!HHIH", packet[offset : offset + 10])
        offset += 10
        if rtype == TYPE_A and rclass & 0x7FFF == CLASS_IN:
            records.append((name, str(ipaddress.IPv4Address(packet[offset : offset + rdlength]))))
        offset += rdlength
    return records


def query(name: str, interface: str) -> list[tuple[str, bytes]]:
    """Every (sender address, reply) received within ``WAIT_S``."""
    query_id = int.from_bytes(os.urandom(2), "big")
    packet = struct.pack("!HHHHHH", query_id, 0, 1, 0, 0, 0)
    packet += encode_name(name) + struct.pack("!HH", TYPE_A, CLASS_IN)
    replies = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(interface))
        sock.sendto(packet, (MDNS_GROUP, MDNS_PORT))
        deadline = time.monotonic() + WAIT_S
        while (remaining := deadline - time.monotonic()) > 0:
            sock.settimeout(remaining)
            try:
                reply, sender = sock.recvfrom(9000)
            except TimeoutError:
                break
            if reply[:2] == packet[:2]:
                replies.append((sender[0], reply))
    return replies


@pytest.mark.stack
def test_ha_host_answers_for_alias(env) -> None:
    name = env["MDNS_ALIAS"]
    address = env["MDNS_ALIAS_ADDRESS"]
    replies = query(name, address)
    by_sender = {sender: a_records(reply) for sender, reply in replies}
    print(f"A records by responder: {by_sender}")
    assert (name, address) in by_sender.get(address, []), (
        f"no A record {name} -> {address} from {address}; responders: {sorted(by_sender)}"
    )
