"""VN gate: Home Assistant over HTTPS through Caddy end to end; the exposure is closed.

One ordered sequence against the host-wide singleton stack:

    make down -> make up -> readiness (VC's readiness, then HTTPS GET / through
    Caddy answering 200; the containers are every container_name in the
    compose config, caddy among them, all running; TCP 443 listening) -> the
    setup scripts create and update nothing (ha_add_wyoming, ha_add_anthropic,
    ha_create_pipeline default and Claude invocations, ollama_pull.sh,
    ha_configure_http.py `updated: false`) -> through https://ha.home.arpa with
    `ha.home.arpa` connected to 127.0.0.1: the frontend loads; WSS `auth_ok`; two
    text runs on the preferred `Claude` pipeline ("what time is it" answered
    locally, "what is the capital of France" answered by Claude with "Paris");
    one spoken run (what-time-is-it.wav) reaching `tts-end`; an
    unauthenticated WSS run refused; `http/config` read over WSS: stable
    `trusted_proxies` exactly ["127.0.0.1/32", "::1/128"],
    `use_x_forwarded_for` true, no pending config and no `revert_at` ->
    exposure: GET http://<LAN address>:8123/api/ with `X-Forwarded-For` is 400
    (the LAN peer is not a trusted proxy) while the same request without the
    header is 401; Whisper, Piper and Ollama listen on 127.0.0.1 only.

Every TLS connection uses a context that trusts `${HOME_AI_DATA}/caddy-root.crt`
and nothing else. `ha.home.arpa` is never resolved through DNS or mDNS: the TCP
connection goes to 127.0.0.1 while SNI, certificate verification and the Host
header carry the name (as tests/test_caddy.py). A connection from this host to
its own LAN address travels over the loopback interface, so the LAN-peer
negative proves HA's proxy trust, not ufw; LAN reachability is probed from
another machine and recorded on N1.4 (#64).

The stack is left running with `Claude` preferred. Readiness is a bounded poll;
once it is reached every assertion is made once, with no retry.

Verified against Home Assistant 2026.9.3 (the NUC's container,
/usr/src/homeassistant/homeassistant/):
- components/http/websocket_api.py:51-80: `http/config` returns `stable`,
  `pending`, `revert_at`, `active_config_type`.
- components/http/forwarded.py:59-60,99-115: a peer sending `X-Forwarded-For`
  gets 400 unless `use_x_forwarded_for` is set and the peer is in
  `trusted_proxies`. The forwarded middleware runs before authentication, so a
  request with no token is still answered 400, and without the header 401.
- components/websocket_api/auth.py:85-95: a first message that is not `auth` is
  answered `auth_invalid` and the connection is closed.
- components/assist_pipeline: as tests/gate/test_vc_claude.py.

The token is read once, held in `_Secret` (whose `repr` is redacted) and never
passed as a bare argument, printed, or put in an assertion message. Transport
errors are re-raised `from None`. The LAN-peer requests carry no token.
`docker compose config` output is never printed. The `PROXY_HOSTS` entries are
printed: they are the addresses under test, not secrets.
"""

import asyncio
import http.client
import json
import re
import socket
import ssl
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
import requests
from helpers.env import require
from helpers.ha_client import HaClient
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from gate.test_vc_claude import (
    ADD_ANTHROPIC,
    ADD_WYOMING,
    CLAUDE_ARGS,
    CLAUDE_NAME,
    CREATE_PIPELINE,
    DOWN_TIMEOUT,
    LOCAL_NAME,
    POLL_INTERVAL,
    READINESS_TIMEOUT,
    REPO_ROOT,
    REQUIRED_CONTAINERS,
    SAMPLE_RATE,
    TIME_WAV,
    UP_TIMEOUT,
    RedactedEnv,
    _Secret,
    anthropic_conversation_entities,
    anthropic_entries,
    assert_local_unchanged,
    assert_routed_through_claude,
    by_type,
    compose_containers,
    compose_states,
    fixture_pcm,
    make,
    named,
    one,
    pipelines,
    run,
    run_script,
    summary,
    wait_ready,
    wyoming_entry_ids,
)

HA_NAME = "ha.home.arpa"
LAN_ADDRESS = "192.168.77.103"
LOOPBACK = "127.0.0.1"
HTTPS_PORT = 443
HA_PORT = 8123
SERVICE_PORTS = (10300, 10200, 11434)
WSS_URL = f"wss://{HA_NAME}/api/websocket"
ROOT_CERT_NAME = "caddy-root.crt"
HA_TITLE = b"<title>Home Assistant</title>"
CADDY_CONTAINER = "caddy"
VN_REQUIRED_CONTAINERS = REQUIRED_CONTAINERS | {CADDY_CONTAINER}

CONFIGURE_HTTP = REPO_ROOT / "scripts" / "ha_configure_http.py"
OLLAMA_PULL = REPO_ROOT / "scripts" / "ollama_pull.sh"
# Written here, not imported from the script, so the script is not its own oracle.
TRUSTED_PROXIES = ["127.0.0.1/32", "::1/128"]
FORWARDED_FOR = "203.0.113.7"

TLS_TIMEOUT = 10.0
WSS_COMMAND_TIMEOUT = 30.0
RUN_TIMEOUT = 120.0
OLLAMA_PULL_TIMEOUT = 300
WS_MAX_MESSAGE_BYTES = 16 * 1024 * 1024


def log(message: str) -> None:
    print(f"[vn-gate] {message}", flush=True)


class GateTransportError(RuntimeError):
    """A TLS or WebSocket failure, raised without the chain that holds the auth message."""


@pytest.fixture(scope="module")
def redacted_env(env) -> RedactedEnv:
    return RedactedEnv(env, env.path)


@pytest.fixture(scope="module")
def token(redacted_env) -> _Secret:
    return _Secret(require(redacted_env, "HA_TOKEN"))


@pytest.fixture(scope="module")
def pinned(data_root: Path) -> ssl.SSLContext:
    """Trusts caddy-root.crt only: no system store is loaded."""
    root = data_root / ROOT_CERT_NAME
    assert root.is_file(), f"{root} is missing; run `make ca`"
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(root))
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    assert len(context.get_ca_certs()) == 1, "the pinned context holds more than caddy-root.crt"
    return context


# --- HTTPS and WSS through Caddy ------------------------------------------------


class _HTTPSConnection(http.client.HTTPSConnection):
    """HTTPS to ``host`` (SNI, verification, ``Host``) over TCP to 127.0.0.1."""

    def __init__(self, host: str, context: ssl.SSLContext):
        super().__init__(host, HTTPS_PORT, timeout=TLS_TIMEOUT, context=context)
        self._tls_context = context

    def connect(self) -> None:
        raw = socket.create_connection((LOOPBACK, self.port), self.timeout)
        self.sock = self._tls_context.wrap_socket(raw, server_hostname=self.host)


def https_get(path: str, context: ssl.SSLContext) -> tuple[int, bytes]:
    connection = _HTTPSConnection(HA_NAME, context)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def wss_connect(context: ssl.SSLContext):
    """The connect context for https://ha.home.arpa's WebSocket; the socket goes to 127.0.0.1."""
    return connect(
        WSS_URL,
        ssl=context,
        host=LOOPBACK,
        port=HTTPS_PORT,
        open_timeout=TLS_TIMEOUT,
        max_size=WS_MAX_MESSAGE_BYTES,
    )


async def _authenticate(ws: ClientConnection, token: _Secret) -> str:
    """Send ``auth``; return the reply type (``auth_ok`` expected by the caller)."""
    first = json.loads(await ws.recv())
    assert first.get("type") == "auth_required", f"expected auth_required, got {first.get('type')!r}"
    await ws.send(json.dumps({"type": "auth", "access_token": token.reveal()}))
    reply = json.loads(await ws.recv())
    return str(reply.get("type"))


async def _authed(context: ssl.SSLContext, token: _Secret, work: Callable[[ClientConnection], Awaitable[Any]]) -> Any:
    async with wss_connect(context) as ws:
        kind = await _authenticate(ws, token)
        assert kind == "auth_ok", f"{WSS_URL}: expected auth_ok, got type={kind!r}"
        return await work(ws)


def wss(what: str, context: ssl.SSLContext, token: _Secret, work, timeout: float) -> Any:
    try:
        return asyncio.run(asyncio.wait_for(_authed(context, token, work), timeout))
    except (OSError, WebSocketException) as err:
        raise GateTransportError(f"{WSS_URL} {what}: {type(err).__name__}: {err}") from None


def wss_auth_kind(context: ssl.SSLContext, token: _Secret) -> str:
    async def attempt() -> str:
        async with wss_connect(context) as ws:
            return await _authenticate(ws, token)

    try:
        return asyncio.run(asyncio.wait_for(attempt(), WSS_COMMAND_TIMEOUT))
    except (OSError, WebSocketException) as err:
        raise GateTransportError(f"{WSS_URL} auth: {type(err).__name__}: {err}") from None


def wss_command(context: ssl.SSLContext, token: _Secret, message: dict[str, Any]) -> Any:
    async def work(ws: ClientConnection) -> Any:
        await ws.send(json.dumps({"id": 1, **message}))
        while True:
            reply = json.loads(await ws.recv())
            if reply.get("id") == 1 and reply.get("type") == "result":
                assert reply.get("success"), f"{message['type']}: {reply.get('error')}"
                return reply.get("result")

    return wss(message["type"], context, token, work, WSS_COMMAND_TIMEOUT)


def wss_run(context: ssl.SSLContext, token: _Secret, message: dict[str, Any], pcm: bytes | None) -> dict[str, Any]:
    """``assist_pipeline/run`` over WSS with no ``pipeline`` field; return result, events and what was sent.

    With ``pcm``, the audio is streamed after ``run-start`` as VC does. Stops at
    ``run-end``, or right after an error result.
    """
    assert "pipeline" not in message

    async def work(ws: ClientConnection) -> dict[str, Any]:
        events: list[dict] = []
        await ws.send(json.dumps(message))
        result = json.loads(await ws.recv())
        assert result.get("id") == 1 and result.get("type") == "result", (
            f"first reply to assist_pipeline/run was not its result: {result}"
        )
        if not result.get("success"):
            return {"result": result, "events": events, "sent": message}
        sent_audio = False
        while True:
            reply = json.loads(await ws.recv())
            if reply.get("type") != "event" or reply.get("id") != 1:
                continue
            event = reply["event"]
            events.append(event)
            if pcm is not None and event["type"] == "run-start" and not sent_audio:
                handler_id = event["data"]["runner_data"]["stt_binary_handler_id"]
                assert isinstance(handler_id, int) and 1 <= handler_id <= 255, (
                    f"stt_binary_handler_id {handler_id!r} is not a one-byte id"
                )
                prefix = bytes([handler_id])
                for offset in range(0, len(pcm), 2048):
                    await ws.send(prefix + pcm[offset : offset + 2048])
                await ws.send(prefix)  # empty payload: end of audio
                sent_audio = True
            if event["type"] == "run-end":
                return {"result": result, "events": events, "sent": message}

    return wss("assist_pipeline/run", context, token, work, RUN_TIMEOUT)


def text_run(context: ssl.SSLContext, token: _Secret, text: str) -> dict[str, Any]:
    message = {
        "id": 1,
        "type": "assist_pipeline/run",
        "start_stage": "intent",
        "end_stage": "intent",
        "input": {"text": text},
    }
    return wss_run(context, token, message, None)


def spoken_run(context: ssl.SSLContext, token: _Secret, pcm: bytes) -> dict[str, Any]:
    message = {
        "id": 1,
        "type": "assist_pipeline/run",
        "start_stage": "stt",
        "end_stage": "tts",
        "input": {"sample_rate": SAMPLE_RATE},
    }
    return wss_run(context, token, message, pcm)


def unauthenticated_wss_run(context: ssl.SSLContext) -> list[Any]:
    """Skip ``auth`` and send ``assist_pipeline/run`` first; return everything received until close."""

    async def attempt() -> list[Any]:
        received: list[Any] = []
        async with wss_connect(context) as ws:
            received.append(json.loads(await ws.recv()))
            await ws.send(
                json.dumps(
                    {
                        "id": 1,
                        "type": "assist_pipeline/run",
                        "start_stage": "intent",
                        "end_stage": "intent",
                        "input": {"text": "what time is it"},
                    }
                )
            )
            try:
                while True:
                    received.append(json.loads(await ws.recv()))
            except ConnectionClosed:
                received.append("<closed>")
        return received

    try:
        return asyncio.run(asyncio.wait_for(attempt(), RUN_TIMEOUT))
    except (OSError, WebSocketException) as err:
        raise GateTransportError(f"{WSS_URL} unauthenticated run: {type(err).__name__}: {err}") from None


def assert_text_on_claude(run_: dict, claude_id: str, engine: str) -> dict:
    """A text run on the preferred pipeline went through `Claude`; return intent-end data."""
    assert run_["result"]["success"] is True, f"assist_pipeline/run result: {run_['result']}"
    events = run_["events"]
    assert not by_type(events, "error"), f"error event(s): {by_type(events, 'error')}"
    assert one(events, "run-start")["data"]["pipeline"] == claude_id
    start = one(events, "intent-start")["data"]
    assert start["engine"] == engine, f"intent-start engine {start['engine']!r}, want {engine!r}"
    assert start["prefer_local_intents"] is True
    assert events[-1]["type"] == "run-end"
    return one(events, "intent-end")["data"]


# --- readiness and host state -----------------------------------------------------


def wait_https(context: ssl.SSLContext) -> float:
    """Poll GET https://ha.home.arpa/ until it answers 200; Caddy answers 502 until HA is up."""
    started = time.monotonic()
    deadline = started + READINESS_TIMEOUT
    while True:
        try:
            status, _ = https_get("/", context)
            pending = None if status == 200 else f"status {status}"
        except (OSError, http.client.HTTPException) as err:
            pending = type(err).__name__
        if pending is None or time.monotonic() >= deadline:
            break
        time.sleep(POLL_INTERVAL)
    elapsed = time.monotonic() - started
    log(f"https readiness {'reached' if pending is None else 'NOT reached'} in {elapsed:.1f}s; pending={pending}")
    assert pending is None, f"https://{HA_NAME}/ not 200 within {READINESS_TIMEOUT}s: {pending}"
    return elapsed


def listen_hosts(ss_output: str, port: int) -> set[str]:
    """Local host parts of every listening socket on ``port`` (``ss -ltnH`` column 4)."""
    hosts = set()
    for line in ss_output.splitlines():
        fields = line.split()
        if len(fields) < 5:
            continue
        host, _, local_port = fields[3].rpartition(":")
        if local_port == str(port):
            hosts.add(host)
    return hosts


def global_ipv4() -> list[str]:
    data = json.loads(run(["ip", "-j", "-4", "addr", "show", "scope", "global"], timeout=30).stdout)
    return [info["local"] for link in data for info in link.get("addr_info", []) if info.get("scope") == "global"]


def lan_api_status(forwarded: bool) -> int:
    """Status of GET http://<LAN address>:8123/api/ with no token, with or without ``X-Forwarded-For``."""
    headers = {"X-Forwarded-For": FORWARDED_FOR} if forwarded else {}
    url = f"http://{LAN_ADDRESS}:{HA_PORT}/api/"
    try:
        return requests.get(url, headers=headers, timeout=TLS_TIMEOUT, allow_redirects=False).status_code
    except requests.RequestException as err:
        raise GateTransportError(f"GET {url}: {type(err).__name__}: {err}") from None


# --- the gate -----------------------------------------------------------------------


@pytest.mark.gate
@pytest.mark.stack
def test_vn_https_end_to_end_exposure_closed(
    redacted_env: RedactedEnv, token: _Secret, pinned: ssl.SSLContext
) -> None:
    gate_started = time.monotonic()
    timings: dict[str, float] = {}

    def phase(name: str, started: float) -> None:
        timings[name] = time.monotonic() - started
        log(f"phase {name}: {timings[name]:.1f}s")

    proxy_hosts = [h.strip() for h in require(redacted_env, "PROXY_HOSTS").split(",") if h.strip()]
    log(f"PROXY_HOSTS: {proxy_hosts}")
    assert HA_NAME in proxy_hosts, f"PROXY_HOSTS lacks {HA_NAME}"
    assert LAN_ADDRESS in proxy_hosts, f"PROXY_HOSTS lacks {LAN_ADDRESS}"
    time_pcm = fixture_pcm(TIME_WAV)
    ollama_model = require(redacted_env, "OLLAMA_MODEL")
    ha = HaClient.from_env(redacted_env)
    containers = compose_containers(redacted_env)
    missing = sorted(VN_REQUIRED_CONTAINERS - containers)
    assert not missing, f"compose config lacks {missing}; derived {sorted(containers)}"

    # 1. Cold restart; readiness of every container and of HTTPS on 443.
    started = time.monotonic()
    make("down", DOWN_TIMEOUT)
    phase("make down", started)
    listed = run(["docker", "ps", "-a", "--format", "{{.Names}}"], timeout=60).stdout.split()
    present = sorted(set(listed) & containers)
    assert not present, f"after make down, docker ps -a still lists {present}"
    started = time.monotonic()
    make("up", UP_TIMEOUT)
    phase("make up", started)
    started = time.monotonic()
    wait_ready(token, ha)
    wait_https(pinned)
    phase("readiness", started)
    states = compose_states(redacted_env)
    log(f"compose ps states={states}")
    assert set(states) == containers, f"compose ps lists {sorted(states)}, expected {sorted(containers)}"
    assert all(state == "running" for state in states.values()), f"not all running: {states}"
    tcp443 = sorted(listen_hosts(run(["ss", "-ltnH"], timeout=30).stdout, HTTPS_PORT))
    log(f"tcp/443 listening on {tcp443}")
    assert tcp443, "nothing listens on TCP 443"

    # 2. The setup scripts create and update nothing.
    started = time.monotonic()
    entries = anthropic_entries(ha)
    assert [entry["state"] for entry in entries] == ["loaded"], f"anthropic entries: {entries}"
    anthropic_entry_id = entries[0]["entry_id"]
    engines = anthropic_conversation_entities(token)
    assert len(engines) == 1, f"anthropic conversation entities: {engines}"
    claude_engine = engines[0]
    wyoming_before = wyoming_entry_ids(ha)
    listing_before = pipelines(token)
    local_before = named(listing_before, LOCAL_NAME)
    claude_before = named(listing_before, CLAUDE_NAME)
    assert len(local_before) == 1 and len(claude_before) == 1
    local_id = local_before[0]["id"]
    claude_id = claude_before[0]["id"]

    out, _ = run_script(ADD_WYOMING)
    outcomes = json.loads(out)
    assert [o["created"] for o in outcomes] == [False, False], f"ha_add_wyoming created an entry: {outcomes}"
    assert sorted(o["entry_id"] for o in outcomes) == wyoming_before
    assert wyoming_entry_ids(ha) == wyoming_before, "wyoming config entries changed"

    out, _ = run_script(ADD_ANTHROPIC)
    reported = json.loads(out)
    assert reported["created"] is False, f"ha_add_anthropic created an entry: {reported}"
    assert reported["updated"] is False, f"ha_add_anthropic updated the subentry: {reported}"
    assert reported["entry_id"] == anthropic_entry_id
    assert reported["conversation_entity"] == claude_engine

    out, err = run_script(CREATE_PIPELINE)
    assert out.strip() == local_id
    assert not re.search(r"^(created|updated|preferred) ", err, re.MULTILINE), "default invocation changed a pipeline"
    out, err = run_script(CREATE_PIPELINE, *CLAUDE_ARGS)
    assert out.strip() == claude_id
    assert not re.search(r"^(created|updated|preferred) ", err, re.MULTILINE), "Claude invocation changed a pipeline"
    assert pipelines(token) == listing_before, "the pipeline listing changed during the setup invocations"

    pulled = run(["bash", str(OLLAMA_PULL)], timeout=OLLAMA_PULL_TIMEOUT)
    log(f"ollama_pull.sh stdout: {pulled.stdout.strip()}")
    assert pulled.stdout.strip() == f"already present: {ollama_model}", "ollama_pull.sh pulled or failed"

    out, _ = run_script(CONFIGURE_HTTP)
    assert json.loads(out) == {
        "updated": False,
        "restarted": False,
        "use_x_forwarded_for": True,
        "trusted_proxies": TRUSTED_PROXIES,
        "active_config_type": "stable",
    }, "ha_configure_http.py did not report updated: false on the stable target"
    phase("scripts", started)

    # 3. Through https://ha.home.arpa (connected to 127.0.0.1): the frontend loads.
    started = time.monotonic()
    status, body = https_get("/", pinned)
    log(f"https://{HA_NAME}/ via {LOOPBACK}: {status}, {len(body)} bytes, title present={HA_TITLE in body}")
    assert status == 200, f"https://{HA_NAME}/ returned {status}"
    assert HA_TITLE in body, f"https://{HA_NAME}/ is not HA's frontend"

    # 4. WSS reaches auth_ok.
    kind = wss_auth_kind(pinned, token)
    log(f"{WSS_URL} via {LOOPBACK}: {kind}")
    assert kind == "auth_ok", f"{WSS_URL}: expected auth_ok, got {kind!r}"

    # 5. Text runs on the preferred Claude pipeline, over WSS.
    listing = wss_command(pinned, token, {"type": "assist_pipeline/pipeline/list"})
    assert listing["preferred_pipeline"] == claude_id, (
        f"preferred is {listing['preferred_pipeline']!r}, want Claude {claude_id!r}"
    )
    time_text = text_run(pinned, token, "what time is it")
    log(f"text time events: {summary(time_text['events'])}")
    time_end = assert_text_on_claude(time_text, claude_id, claude_engine)
    time_response = time_end["intent_output"]["response"]
    log(f"text time: processed_locally={time_end['processed_locally']} "
        f"reply={time_response['speech']['plain']['speech']!r}")
    assert time_end["processed_locally"] is True
    assert time_response["response_type"] == "action_done"
    assert re.search(r"\d", time_response["speech"]["plain"]["speech"]), "time reply contains no digit"

    france_text = text_run(pinned, token, "what is the capital of France")
    log(f"text france events: {summary(france_text['events'])}")
    france_end = assert_text_on_claude(france_text, claude_id, claude_engine)
    france_response = france_end["intent_output"]["response"]
    france_reply = france_response["speech"]["plain"]["speech"]
    log(f"text france: processed_locally={france_end['processed_locally']} reply={france_reply!r}")
    assert france_end["processed_locally"] is False
    assert france_response["response_type"] != "error", f"error response: {france_response}"
    assert "Paris" in france_reply, f"reply {france_reply!r} does not contain 'Paris'"
    phase("wss text runs", started)

    # 6. One spoken run (what-time-is-it.wav) reaches tts-end, over WSS.
    started = time.monotonic()
    spoken = spoken_run(pinned, token, time_pcm)
    log(f"spoken time events: {summary(spoken['events'])}")
    spoken_stt, spoken_end = assert_routed_through_claude(spoken, claude_id, claude_engine)
    spoken_tts = one(spoken["events"], "tts-end")["data"]["tts_output"]
    log(f"spoken time: stt={spoken_stt!r} processed_locally={spoken_end['processed_locally']} "
        f"tts-end mime={spoken_tts.get('mime_type')!r} url={spoken_tts.get('url')!r}")
    assert "time" in spoken_stt, f"stt-end text {spoken_stt!r} does not contain 'time'"
    assert spoken_end["processed_locally"] is True
    assert spoken_tts["mime_type"] == "audio/mpeg"
    assert spoken_tts["url"], "tts-end has no url"
    phase("wss spoken run", started)

    # 7. Unauthenticated WSS refused.
    received = unauthenticated_wss_run(pinned)
    log(f"unauthenticated wss received: {received}")
    assert received[0].get("type") == "auth_required"
    assert not any(isinstance(m, dict) and m.get("type") in ("result", "event") for m in received), (
        f"an unauthenticated socket received a result or event: {received}"
    )
    assert received[-1] == "<closed>", "the unauthenticated socket was not closed"
    assert any(isinstance(m, dict) and m.get("type") == "auth_invalid" for m in received) or received[1:] == ["<closed>"], (
        f"the unauthenticated socket was neither answered auth_invalid nor closed at once: {received}"
    )

    # 8. HA's stored HTTP config, read over WSS.
    current = wss_command(pinned, token, {"type": "http/config"})
    stable = current["stable"]
    log(f"http/config: stable.trusted_proxies={stable.get('trusted_proxies')!r} "
        f"stable.use_x_forwarded_for={stable.get('use_x_forwarded_for')!r} "
        f"pending is None={current.get('pending') is None} revert_at={current.get('revert_at')!r} "
        f"active_config_type={current.get('active_config_type')!r}")
    assert stable.get("trusted_proxies") == TRUSTED_PROXIES, "stable.trusted_proxies is not exactly the local proxies"
    assert stable.get("use_x_forwarded_for") is True
    assert current.get("pending") is None, "a pending HTTP config is stored"
    assert current.get("revert_at") is None, "a revert is scheduled"

    # 9. Exposure: the LAN peer is not a trusted proxy; the services listen on loopback only.
    addresses = global_ipv4()
    log(f"global IPv4: {addresses}")
    assert LAN_ADDRESS in addresses, f"{LAN_ADDRESS} is not one of this host's addresses"
    plain = lan_api_status(forwarded=False)
    forwarded = lan_api_status(forwarded=True)
    log(f"GET http://{LAN_ADDRESS}:{HA_PORT}/api/ no token: without X-Forwarded-For {plain}; "
        f"with X-Forwarded-For: {FORWARDED_FOR} {forwarded}")
    assert plain == 401, f"without X-Forwarded-For: {plain}, want 401"
    assert forwarded == 400, f"with X-Forwarded-For from the LAN peer: {forwarded}, want 400"

    ss_output = run(["ss", "-ltnH"], timeout=30).stdout
    listeners = {port: sorted(listen_hosts(ss_output, port)) for port in SERVICE_PORTS}
    log(f"service listeners: {listeners}")
    for port, hosts in listeners.items():
        assert hosts == [LOOPBACK], f"port {port} listens on {hosts}"

    # 10. Leave the stack running with Claude preferred and Local unchanged.
    final = pipelines(token)
    assert final["preferred_pipeline"] == claude_id, "Claude is no longer preferred"
    assert_local_unchanged(token, ha, final, local_id)
    assert all(state == "running" for state in compose_states(redacted_env).values())

    log(f"timings: {', '.join(f'{k}={v:.1f}s' for k, v in timings.items())}")
    log(f"gate total: {time.monotonic() - gate_started:.1f}s; stack left running, {CLAUDE_NAME} preferred")
