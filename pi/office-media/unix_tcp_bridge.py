"""Accept on a Unix socket and relay each connection to a TCP address, both directions.

Usage: unix_tcp_bridge.py SOCKET_PATH HOST PORT

Runs inside the Guitarix engine's network namespace, so the engine's RPC port
is reachable only through SOCKET_PATH (mode 0600). If the engine refuses a
connection, the client is closed and the failure is logged; the bridge keeps
accepting.
"""

import os
import socket
import sys
import threading


def pump(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def serve(path: str, host: str, port: int) -> None:
    if os.path.exists(path):
        os.unlink(path)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old_umask = os.umask(0o177)
    try:
        srv.bind(path)
    finally:
        os.umask(old_umask)
    srv.listen(8)
    print(f"bridge {path} -> {host}:{port}", flush=True)
    while True:
        client, _ = srv.accept()
        try:
            upstream = socket.create_connection((host, port), timeout=5)
            upstream.settimeout(None)
        except OSError as exc:
            print(f"bridge: cannot reach {host}:{port}: {exc}", file=sys.stderr, flush=True)
            client.close()
            continue
        threading.Thread(target=pump, args=(client, upstream), daemon=True).start()
        threading.Thread(target=pump, args=(upstream, client), daemon=True).start()


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    serve(sys.argv[1], sys.argv[2], int(sys.argv[3]))
