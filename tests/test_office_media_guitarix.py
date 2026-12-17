"""The office-media Pi's Guitarix rig and its web UI, as installed on the Pi.

Files under ``pi/office-media/`` are copies of what runs on the Pi:

- ``guitarix-engine`` and ``guitarix-engine.service``: the headless engine in a
  private network namespace (its JSON-RPC port has no authentication, so it
  must never listen on the LAN), wired by PipeWire node name, with a bridge
  from a Unix socket to the RPC port.
- ``unix_tcp_bridge.py``: that bridge.
- ``guitarix-webui.service``: upstream's bundled websockify, serving the web
  UI on loopback. The pip websockify rejects the text frames the web UI sends.
- ``guitarix-webui-wss.patch``: makes the web UI use ``wss://`` on 443 when the
  page is served over HTTPS.
- ``Caddyfile``: HTTPS in front of websockify, for private and link-local
  client addresses; no login.
"""

import configparser
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

PI = Path(__file__).resolve().parent.parent / "pi" / "office-media"
ENGINE_SCRIPT = PI / "guitarix-engine"
ENGINE_UNIT = PI / "guitarix-engine.service"
WEBUI_UNIT = PI / "guitarix-webui.service"
BRIDGE = PI / "unix_tcp_bridge.py"
PATCH = PI / "guitarix-webui-wss.patch"
CADDYFILE = PI / "Caddyfile"
CADDY_DROPIN = PI / "caddy-guitarix.conf"

JAM = "alsa_input.usb-Apogee_Electronics_JAM_96k-00.mono-fallback:capture_MONO"
SMSL = "alsa_output.usb-SMSL_SMSL_USB_AUDIO-00.analog-stereo"
# The safety limiter sink in front of the SMSL (pi/office-media/limiter/office-limiter.conf).
LIMITER = "office_limiter"
SCARLETT = "alsa_input.usb-Focusrite_Scarlett_2i2_USB-00.analog-stereo"
# The instrument input mixer (pi/office-media/input/office-instrument-in.conf).
MIXER = "office_instrument_in"


def load_unit(path: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, strict=True)
    parser.optionxform = str
    with path.open() as handle:
        parser.read_file(handle)
    return parser


def script_lines() -> list[str]:
    return [line.strip() for line in ENGINE_SCRIPT.read_text().splitlines()
            if line.strip() and not line.strip().startswith("#")]


def guitarix_args() -> list[str]:
    for line in script_lines():
        if " guitarix " in f" {line} ":
            return shlex.split(line.rstrip("&").strip())
    raise AssertionError("no guitarix command line in guitarix-engine")


# --- engine script -----------------------------------------------------------


def test_engine_script_stops_on_first_error():
    assert "set -euo pipefail" in script_lines()


def test_engine_runs_in_private_network_namespace():
    text = ENGINE_SCRIPT.read_text()
    assert re.search(r"exec unshare -rn\b", text), "engine must run in its own network namespace"
    assert "ip link set lo up" in text


def test_engine_is_headless_with_rpc_and_autosave():
    args = guitarix_args()
    assert args[:3] == ["pw-jack", "-p", "256"], "256-frame period: 128 gave about one xrun a minute on 2026-11-28, 256 none in 87 s"
    rest = args[3:]
    assert rest[0] == "guitarix"
    for flag in ("-N", "-J", "-a"):
        assert flag in rest, f"guitarix needs {flag}"
    assert rest[rest.index("-p") + 1] == "7000"
    assert "-K" not in rest, "-K would drop changes made from the web UI"


def test_engine_links_by_node_name():
    text = ENGINE_SCRIPT.read_text()
    assert f'JAM="{JAM}"' in text
    assert f'OUT="{LIMITER}"' in text
    assert SMSL not in text, "linking to the SMSL directly would bypass the safety limiter"
    assert f'SCARLETT="{SCARLETT}"' in text
    assert f'MIXER="{MIXER}"' in text
    assert 'ensure_link "$JAM" "${MIXER}:input_AUX0"' in text
    assert 'ensure_link "${SCARLETT}:capture_FL" "${MIXER}:input_AUX1"' in text
    assert 'ensure_link "${SCARLETT}:capture_FR" "${MIXER}:input_AUX2"' in text
    assert 'ensure_link "${MIXER}.output:output_MONO" gxweb_amp:in_0' in text
    assert 'ensure_link "$JAM" gxweb_amp:in_0' not in text, "inputs reach Guitarix only through the mixer"
    assert "ensure_link gxweb_amp:out_0 gxweb_fx:in_0" in text
    assert 'ensure_link gxweb_fx:out_0 "${OUT}:playback_FL"' in text
    assert 'ensure_link gxweb_fx:out_1 "${OUT}:playback_FR"' in text
    assert not re.search(r"pw-link\s+\d", text), "numeric PipeWire IDs change across restarts"


def test_engine_fails_when_ports_never_appear():
    text = ENGINE_SCRIPT.read_text()
    assert "wait_for_port" in text
    assert re.search(r"exit 1", text), "a missing port must fail the unit, not continue unwired"


def test_engine_starts_the_bridge_on_the_runtime_socket():
    text = ENGINE_SCRIPT.read_text()
    assert re.search(
        r'python3 -u "\$HOME/\.local/bin/unix_tcp_bridge\.py" "\$GX_ENGINE_SOCK" 127\.0\.0\.1 7000 &', text)


# --- engine script, run against stub commands ---------------------------------

STUB_PW_LINK = r"""#!/usr/bin/env bash
# Stub pw-link: ports come from $STUB/ports_{o,i}; links live in $STUB/links.
case "$1" in
  -o) cat "$STUB/ports_o" ;;
  -i) cat "$STUB/ports_i" ;;
  -l) cat "$STUB/links" ;;
  *)
    grep -qxF "$1" "$STUB/ports_o" || { echo "no port $1" >&2; exit 1; }
    grep -qxF "$2" "$STUB/ports_i" || { echo "no port $2" >&2; exit 1; }
    if grep -qxF "$1 $2" "$STUB/links"; then echo "failed to link ports: File exists" >&2; exit 1; fi
    echo "$1 $2" >> "$STUB/links" ;;
esac
"""

STUB_PW_JACK = """#!/usr/bin/env bash
shift 2   # drop -p 256
exec "$@"
"""

STUB_GUITARIX = """#!/usr/bin/env bash
sleep "${STUB_GX_LIFETIME:-1000}"
exit 3
"""

STUB_SLEEPER = """#!/usr/bin/env bash
exec sleep 1000
"""

EXPECTED_LINKS = [
    f"{JAM} {MIXER}:input_AUX0",
    f"{SCARLETT}:capture_FL {MIXER}:input_AUX1",
    f"{SCARLETT}:capture_FR {MIXER}:input_AUX2",
    f"{MIXER}.output:output_MONO gxweb_amp:in_0",
    "gxweb_amp:out_0 gxweb_fx:in_0",
    f"gxweb_fx:out_0 {LIMITER}:playback_FL",
    f"gxweb_fx:out_1 {LIMITER}:playback_FR",
]


def make_stubs(root: Path) -> dict:
    bin_dir = root / "bin"
    bin_dir.mkdir()
    for name, body in {"pw-link": STUB_PW_LINK, "pw-jack": STUB_PW_JACK, "guitarix": STUB_GUITARIX,
                       "python3": STUB_SLEEPER, "ip": "#!/bin/sh\nexit 0\n"}.items():
        path = bin_dir / name
        path.write_text(body)
        path.chmod(0o755)
    (root / "ports_o").write_text("\n".join([JAM, f"{SCARLETT}:capture_FL", f"{SCARLETT}:capture_FR",
                                             f"{MIXER}.output:output_MONO",
                                             "gxweb_amp:out_0", "gxweb_fx:out_0", "gxweb_fx:out_1"]) + "\n")
    (root / "ports_i").write_text("\n".join([f"{MIXER}:input_AUX0", f"{MIXER}:input_AUX1", f"{MIXER}:input_AUX2",
                                             "gxweb_amp:in_0", "gxweb_fx:in_0",
                                             f"{LIMITER}:playback_FL", f"{LIMITER}:playback_FR"]) + "\n")
    (root / "links").write_text("")
    env = dict(os.environ)
    env.update(PATH=f"{bin_dir}:{env['PATH']}", STUB=str(root), HOME=str(root),
               GX_ENGINE_SOCK=str(root / "engine.sock"), GX_RELINK_INTERVAL="0.2")
    return env


def links(root: Path) -> list[str]:
    return [l for l in (root / "links").read_text().splitlines() if l]


def wait_until(predicate, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return predicate()


def run_engine_script(env: dict) -> subprocess.Popen:
    return subprocess.Popen([str(ENGINE_SCRIPT), "--in-netns"], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            start_new_session=True)


def stop(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait(timeout=5)


def test_engine_script_makes_all_links(tmp_path):
    env = make_stubs(tmp_path)
    proc = run_engine_script(env)
    try:
        assert wait_until(lambda: sorted(links(tmp_path)) == sorted(EXPECTED_LINKS), 10), links(tmp_path)
    finally:
        stop(proc)


def test_engine_script_relinks_a_dropped_link(tmp_path):
    """On 2026-11-28 the JAM link made during boot was gone a minute later."""
    env = make_stubs(tmp_path)
    proc = run_engine_script(env)
    try:
        assert wait_until(lambda: len(links(tmp_path)) == len(EXPECTED_LINKS), 10)
        kept = [l for l in links(tmp_path) if not l.startswith(JAM)]
        (tmp_path / "links").write_text("\n".join(kept) + "\n")
        assert wait_until(lambda: f"{JAM} {MIXER}:input_AUX0" in links(tmp_path), 5), "JAM link not restored"
        assert len(links(tmp_path)) == len(EXPECTED_LINKS)
    finally:
        stop(proc)


def test_engine_script_exits_nonzero_when_engine_dies(tmp_path):
    env = make_stubs(tmp_path)
    env["STUB_GX_LIFETIME"] = "2"
    proc = run_engine_script(env)
    try:
        code = proc.wait(timeout=15)
    finally:
        stop(proc)
    assert code != 0


# --- engine unit -------------------------------------------------------------


def test_engine_unit_runs_the_script_and_restarts():
    unit = load_unit(ENGINE_UNIT)
    assert unit["Service"]["ExecStart"] == "%h/.local/bin/guitarix-engine"
    assert unit["Service"]["Restart"] == "on-failure"
    assert unit["Install"]["WantedBy"] == "default.target"
    assert "pipewire.service" in unit["Unit"]["After"]


def test_engine_unit_kills_quickly_on_stop():
    """Guitarix ignored SIGTERM on 2026-11-28 and held the unit in deactivating."""
    unit = load_unit(ENGINE_UNIT)
    assert int(unit["Service"]["TimeoutStopSec"]) <= 10


def test_engine_unit_passes_socket_path():
    unit = load_unit(ENGINE_UNIT)
    assert unit["Service"]["Environment"] == "GX_ENGINE_SOCK=%t/guitarix-engine.sock"


# --- web UI unit -------------------------------------------------------------


def test_webui_unit_uses_bundled_websockify_on_loopback():
    unit = load_unit(WEBUI_UNIT)
    args = shlex.split(unit["Service"]["ExecStart"])
    assert args[:3] == ["/usr/bin/python3", "-m", "websockify.websocketproxy"]
    assert "--web=%h/guitarix-web" in args, "webroot: nodots-guitarix-ui build, upstream UI under /legacy"
    assert "--unix-target=%t/guitarix-engine.sock" in args
    assert args[-1] == "127.0.0.1:8000"
    assert unit["Service"]["WorkingDirectory"] == "%h/guitarix-webui-src/trunk/webui"


def test_webui_unit_follows_the_engine():
    unit = load_unit(WEBUI_UNIT)
    assert "guitarix-engine.service" in unit["Unit"]["Requires"]
    assert "guitarix-engine.service" in unit["Unit"]["After"]
    assert unit["Install"]["WantedBy"] == "default.target"


# --- wss patch ---------------------------------------------------------------


def test_patch_targets_app_js_and_uses_page_scheme():
    text = PATCH.read_text()
    assert "+++ b/trunk/webui/source/App.js" in text
    added = [l[1:] for l in text.splitlines() if l.startswith("+") and not l.startswith("+++")]
    joined = "\n".join(added)
    assert "wss" in joined and "document.location.protocol" in joined
    assert "443" in joined


# --- Caddy -------------------------------------------------------------------


def test_caddy_serves_https_to_loopback_for_lan_clients_only():
    """No login: Safari on the iPad asked for the Basic-auth password on every refresh
    (2026-11-28). Access is limited to private and link-local addresses instead."""
    text = CADDYFILE.read_text()
    assert re.search(r"^office-media\.home\.arpa, office-media\.local, 192\.168\.77\.106 \{", text, re.MULTILINE)
    assert "tls internal" in text
    assert "basicauth" not in text
    assert re.search(r"^\s*@outside not remote_ip private_ranges fe80::/10\s*$", text, re.MULTILINE)
    # abort sorts after reverse_proxy in Caddy's directive order, so it sits in a handle block
    assert re.search(r"^\s*handle @outside \{\s*abort\s*\}\s*$", text, re.MULTILINE)
    assert "reverse_proxy 127.0.0.1:8000" in text


def test_caddy_serves_new_ui_at_root_and_upstream_under_legacy():
    text = CADDYFILE.read_text()
    assert not re.search(r"redir / /debug\.html", text), "/ is the nodots-guitarix-ui build now"
    assert re.search(r"^\s*redir /legacy /legacy/debug\.html\s*$", text, re.MULTILINE)
    assert re.search(r"^\s*redir /legacy/ /legacy/debug\.html\s*$", text, re.MULTILINE)


def test_caddy_revalidates_the_ui_entry_page():
    """index.html names the hashed asset files; a cached copy would load an old build."""
    assert re.search(r'^\s*header /\s+Cache-Control "no-cache"\s*$', CADDYFILE.read_text(), re.MULTILINE)


def test_caddy_login_files_are_gone():
    assert not CADDY_DROPIN.exists(), "the credentials drop-in served the removed basicauth"


# --- bridge (runs it) --------------------------------------------------------


def start_echo_server() -> tuple[socket.socket, int]:
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            data = conn.recv(1024)
            conn.sendall(b"echo:" + data)
            conn.close()

    threading.Thread(target=serve, daemon=True).start()
    return srv, srv.getsockname()[1]


def connect_unix(path: Path, timeout: float = 5.0) -> socket.socket:
    deadline = time.time() + timeout
    while True:
        try:
            s = socket.socket(socket.AF_UNIX)
            s.settimeout(timeout)
            s.connect(str(path))
            return s
        except OSError:
            s.close()
            if time.time() > deadline:
                raise
            time.sleep(0.05)


def run_bridge(sock_path: Path, port: int) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, str(BRIDGE), str(sock_path), "127.0.0.1", str(port)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def short_sock_dir() -> Path:
    # AF_UNIX paths are limited to ~104 bytes on macOS; pytest's tmp_path is longer.
    return Path(tempfile.mkdtemp(prefix="gxb", dir="/tmp"))


def test_bridge_relays_both_directions():
    srv, port = start_echo_server()
    d = short_sock_dir()
    proc = run_bridge(d / "b.sock", port)
    try:
        s = connect_unix(d / "b.sock")
        s.sendall(b"ping")
        assert s.recv(1024) == b"echo:ping"
        s.close()
    finally:
        proc.kill()
        srv.close()


def test_bridge_socket_is_owner_only():
    srv, port = start_echo_server()
    d = short_sock_dir()
    proc = run_bridge(d / "b.sock", port)
    try:
        connect_unix(d / "b.sock").close()
        assert (d / "b.sock").stat().st_mode & 0o777 == 0o600
    finally:
        proc.kill()
        srv.close()


def test_bridge_survives_unreachable_upstream():
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    dead_port = probe.getsockname()[1]
    probe.close()
    d = short_sock_dir()
    proc = run_bridge(d / "b.sock", dead_port)
    try:
        s = connect_unix(d / "b.sock")
        assert s.recv(1024) == b"", "client must be closed when the engine is unreachable"
        s.close()
        time.sleep(0.2)
        assert proc.poll() is None, "bridge must keep accepting after an upstream failure"
    finally:
        proc.kill()
        _, err = proc.communicate(timeout=5)
    assert "127.0.0.1" in err and str(dead_port) in err, "the failure must be logged with its target"


# --- UI deploy script (runs it against stub ssh/rsync/npm) ----------------------

DEPLOY = Path(__file__).resolve().parent.parent / "scripts" / "deploy_guitarix_ui.sh"

STUB_SSH = """#!/usr/bin/env bash
# Stub ssh: run the remote command locally, with $FAKE_REMOTE_HOME as the remote $HOME.
shift  # host
HOME="$FAKE_REMOTE_HOME" bash -c "$*"
"""

STUB_RSYNC = """#!/usr/bin/env bash
# Stub rsync: map host:path to $FAKE_REMOTE_HOME/path and run the real rsync.
args=()
for a in "$@"; do
  if [[ "$a" == *:* && "$a" != -* ]]; then args+=("$FAKE_REMOTE_HOME/${a#*:}"); else args+=("$a"); fi
done
exec /usr/bin/rsync "${args[@]}"
"""

STUB_NPM = """#!/usr/bin/env bash
# Stub npm: `ci` does nothing; `run build` writes a dist like Vite's.
if [[ "$1" == "run" && "$2" == "build" ]]; then
  mkdir -p dist/assets && echo "<html>ui $(git rev-parse --short HEAD)</html>" > dist/index.html && echo js > dist/assets/index-abc.js
fi
"""


def make_ui_repo(root: Path) -> tuple[Path, str]:
    repo = root / "ui-repo"
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, env=env)
    (repo / "package.json").write_text("{}")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "ui"], check=True, env=env)
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, env=env,
                         capture_output=True, text=True).stdout.strip()
    return repo, sha


def run_deploy(root: Path, repo: Path, ref: str) -> subprocess.CompletedProcess:
    stubs = root / "bin"
    stubs.mkdir(exist_ok=True)
    for name, body in {"ssh": STUB_SSH, "rsync": STUB_RSYNC, "npm": STUB_NPM}.items():
        (stubs / name).write_text(body)
        (stubs / name).chmod(0o755)
    env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "FAKE_REMOTE_HOME": str(root / "pi"),
           "GUITARIX_UI_REPO": str(repo)}
    return subprocess.run([str(DEPLOY), ref, "office-media"], env=env, capture_output=True, text=True, check=False)


def test_deploy_installs_build_with_version_and_legacy_link(tmp_path):
    repo, sha = make_ui_repo(tmp_path)
    (tmp_path / "pi").mkdir()
    result = run_deploy(tmp_path, repo, "main")
    assert result.returncode == 0, result.stderr
    web = tmp_path / "pi" / "guitarix-web"
    assert (web / "index.html").read_text().startswith("<html>ui ")
    assert (web / "VERSION").read_text().strip() == sha
    assert os.readlink(web / "legacy") == str(tmp_path / "pi" / "guitarix-webui-src" / "trunk" / "webui")


def test_deploy_removes_stale_files_and_keeps_legacy(tmp_path):
    repo, _ = make_ui_repo(tmp_path)
    web = tmp_path / "pi" / "guitarix-web"
    (web / "assets").mkdir(parents=True)
    (web / "assets" / "index-old.js").write_text("old")
    assert run_deploy(tmp_path, repo, "main").returncode == 0
    assert not (web / "assets" / "index-old.js").exists()
    assert (web / "legacy").is_symlink()


def test_deploy_requires_a_ref(tmp_path):
    result = subprocess.run([str(DEPLOY)], capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "usage" in result.stderr


def test_deploy_fails_on_unknown_ref(tmp_path):
    repo, _ = make_ui_repo(tmp_path)
    (tmp_path / "pi").mkdir()
    result = run_deploy(tmp_path, repo, "no-such-ref")
    assert result.returncode != 0
    assert not (tmp_path / "pi" / "guitarix-web" / "index.html").exists()


def test_caddy_streams_the_coach_under_coach():
    """The coach's Server-Sent Events need flushing as they are written, not buffered."""
    assert re.search(
        r"handle_path /coach/\* \{\s*reverse_proxy 127\.0\.0\.1:8010 \{\s*flush_interval -1\s*\}\s*\}",
        CADDYFILE.read_text(),
    )
