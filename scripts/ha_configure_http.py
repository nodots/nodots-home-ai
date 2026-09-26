#!/usr/bin/env python3
"""Make Home Assistant trust a reverse proxy on its own host, through its stored HTTP config.

Home Assistant 2026.9.3 keeps its HTTP settings in its own store and ignores
``http:`` YAML after a one-time import, so the only way to set
``use_x_forwarded_for`` and ``trusted_proxies`` is the WebSocket API:
``http/config`` (read), ``http/config/configure`` (store a pending config and
restart) and ``http/config/promote`` (make the pending config stable). An
unpromoted pending config is reverted five minutes after the restart.

Steps:

1. Wait up to ``RUNNING_WAIT_SECONDS`` for ``get_config`` to report
   ``state: RUNNING``, then read ``http/config``. A ``pending`` config with an
   ``error`` (a failed earlier trial) is reported and overwritten. A
   ``pending`` config without an ``error`` is refused: with ``revert_at`` set it
   is a trial in progress, with ``revert_at`` null it was stored but never
   applied.
2. If ``stable`` already has ``use_x_forwarded_for: true`` and
   ``trusted_proxies`` exactly ``TRUSTED_PROXIES``, print ``updated: false``
   and stop. Any other non-empty ``stable.trusted_proxies`` is refused: proxy
   lists are never merged.
3. ``POST /api/config/core/check_config`` must return ``valid``; otherwise stop
   before changing anything (HA refuses a restart on an invalid configuration,
   which would leave the pending config stored but never applied).
4. Send ``http/config/configure`` with the whole ``stable`` config minus
   ``created_at``, ``error`` and ``error_message``, plus the two keys. A result
   of ``restart: false`` is re-read: ``pending`` null means nothing changed
   (``updated: false``); anything else is rolled back.
5. Poll ``http/config`` until ``active_config_type`` is ``pending`` and
   ``pending`` is the config just stored (the two keys, the same
   ``created_at`` throughout, no ``error``). Until HA is back, the bound is
   ``RESTART_WAIT_SECONDS``; from then on it is ``revert_at`` minus
   ``REVERT_MARGIN_SECONDS``.
6. Wait, within that deadline, for ``state: RUNNING``. ``GET
   http://127.0.0.1:<port of --url>/api/`` with the token and
   ``X-Forwarded-For: 203.0.113.7`` must return 200; then ``http/config/promote``; then ``pending`` and ``revert_at``
   must be null and ``stable`` must hold the two keys.
7. Any failure from step 4 on sends ``http/config/configure`` with
   ``{"config": null}`` (clears ``pending`` and restarts onto ``stable``;
   retried while HA is not running, since HA refuses it then),
   waits up to ``RESTART_WAIT_SECONDS`` for ``active_config_type: stable``
   with no ``pending``, reports and exits non-zero. The five-minute timer is
   never relied on: HA schedules it only after a restart that happened.

Prints one JSON object on stdout: ``updated``, ``restarted``,
``use_x_forwarded_for``, ``trusted_proxies`` and ``active_config_type``.
Diagnostics go to stderr. Exit status is non-zero on any refusal or failure.
The token is never printed.

Verified against the running Home Assistant 2026.9.3 container,
``/usr/src/homeassistant/homeassistant/``:

- ``components/http/websocket_api.py:51-80``: ``http/config`` returns
  ``stable``, ``pending``, ``revert_at``, ``active_config_type``, ``default``;
  ``:83-139``: ``http/config/configure`` takes ``config`` (``None`` or the
  storage schema plus ``_validate_trusted_proxies``, :28-40), is refused unless
  HA is running (:115-122), stores it as pending, answers ``{"restart": bool}``
  (restart when the pending slot changed, :133-136) and then restarts (:138-139);
  ``:142-167``: ``http/config/promote``.
- ``components/http/config.py:81``: ``AUTO_REVERT_DELAY`` is 5 minutes;
  ``:84-88,172-183``: the metadata keys ``created_at``, ``error``,
  ``error_message``; ``:138-164``: the storage schema, ``use_x_forwarded_for``
  and ``trusted_proxies`` at :153-154, trusted proxies normalised by
  ``ip_network`` (:133-135); ``:367-388``: a pending config equal to stable is
  dropped, an identical clean pending one is kept with its ``created_at``, and
  otherwise ``created_at`` is set and the error cleared; ``:390-409``: promote;
  ``:196-275``: YAML is imported once, then the store is used, and a pending
  config in use schedules the revert (:270-272, :411-431); ``:537-556``: a
  pending config with an ``error`` is never applied again.
- ``components/http/forwarded.py:59-60,99-115``: a peer sending
  ``X-Forwarded-For`` gets 400 unless ``use_x_forwarded_for`` is set and the
  peer is in ``trusted_proxies``.
- ``components/homeassistant/__init__.py:216-233``: the restart service checks
  the configuration first and raises instead of restarting when it is invalid.
- ``components/config/core.py:26-46``: ``POST /api/config/core/check_config``
  returns ``{"result": "valid" | "invalid", "errors", "warnings"}``.
- ``core_config.py:710``: ``get_config`` carries ``state``
  (``CoreState.value``, ``RUNNING`` once started).
"""

import argparse
import asyncio
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))

from helpers.env import load_env, require
from helpers.ha_client import HaClient, HaCommandError, HaConnectionError

TRUSTED_PROXIES = ["127.0.0.1/32", "::1/128"]
FORWARDED_FOR = "203.0.113.7"
META_KEYS = ("created_at", "error", "error_message")
CHECK_CONFIG_PATH = "/api/config/core/check_config"
API_PATH = "/api/"
LOOPBACK = "127.0.0.1"
DEFAULT_PORT = 8123
RUNNING = "RUNNING"

RUNNING_WAIT_SECONDS = 300.0
RESTART_WAIT_SECONDS = 300.0
REVERT_MARGIN_SECONDS = 60.0
POLL_SECONDS = 2.0
# Per-request timeout while polling, so one hung call cannot stretch a wait.
POLL_REQUEST_TIMEOUT = 10.0
# Any run of this many characters of the token in a message is redacted.
REDACT_SLICE = 8


class Refused(RuntimeError):
    """A precondition does not hold; nothing was changed."""


class ConfigureFailed(RuntimeError):
    """A failure after ``http/config/configure`` was sent; the change is rolled back."""


def _log(message: str) -> None:
    print(f"ha_configure_http: {message}", file=sys.stderr)


def _ws(client: HaClient, type: str, **payload) -> object:
    return asyncio.run(client.ws_call(type, **payload))


def _poll_ws(client: HaClient, type: str, **payload) -> object | None:
    """One WebSocket call while HA may be restarting; ``None`` if it is unreachable."""
    timeout = client.timeout
    client.timeout = POLL_REQUEST_TIMEOUT
    try:
        return _ws(client, type, **payload)
    except HaConnectionError:
        return None
    except HaCommandError as err:
        # While starting, a command may not be registered yet.
        if "unknown_command" in str(err):
            return None
        raise
    finally:
        client.timeout = timeout


def wait_running(client: HaClient, wait: float) -> None:
    deadline = time.monotonic() + wait
    state = None
    while True:
        config = _poll_ws(client, "get_config")
        state = config.get("state") if isinstance(config, dict) else None
        if state == RUNNING:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Home Assistant not {RUNNING} after {wait:.0f} s (state={state!r})")
        time.sleep(POLL_SECONDS)


def wait_restart_begins(client: HaClient, deadline: float) -> None:
    """Poll ``get_config`` until HA is unreachable or not ``RUNNING``; raise at ``deadline``."""
    while True:
        config = _poll_ws(client, "get_config")
        if config is None or config.get("state") != RUNNING:
            return
        if time.monotonic() >= deadline:
            raise ConfigureFailed("rollback: the restart it requested was never seen to begin")
        time.sleep(POLL_SECONDS)


def read_config(client: HaClient) -> dict:
    return _ws(client, "http/config")


def strip_meta(config: dict) -> dict:
    return {k: v for k, v in config.items() if k not in META_KEYS}


def check_pending(current: dict) -> None:
    """Step 1: report a failed pending config; refuse a clean one."""
    pending = current.get("pending")
    if pending is None:
        return
    created = pending.get("created_at")
    if pending.get("error") is not None:
        _log(
            f"pending config created_at={created} failed its trial: error={pending.get('error')!r} "
            f"error_message={pending.get('error_message')!r}; it will be overwritten"
        )
        return
    if current.get("revert_at") is not None:
        raise Refused(
            f"a pending config (created_at={created}) is on trial, reverting at {current['revert_at']}; "
            "promote it or let it revert, then run again"
        )
    raise Refused(
        f"a pending config (created_at={created}) is stored but was never applied (revert_at is null); "
        "clear it with http/config/configure {\"config\": null} or apply it, then run again"
    )


def at_target(stable: dict) -> bool:
    """Step 2: whether ``stable`` already trusts exactly the local proxies; refuse foreign ones."""
    proxies = stable.get("trusted_proxies")
    if proxies and proxies != TRUSTED_PROXIES:
        raise Refused(
            f"stable trusted_proxies is {proxies!r}, not {TRUSTED_PROXIES!r}; proxy lists are never merged"
        )
    return stable.get("use_x_forwarded_for") is True and proxies == TRUSTED_PROXIES


def check_config(client: HaClient) -> None:
    """Step 3: HA's configuration check must pass, or the restart would be refused."""
    result = client.post(CHECK_CONFIG_PATH)
    if not isinstance(result, dict) or result.get("result") != "valid":
        errors = result.get("errors") if isinstance(result, dict) else result
        raise Refused(f"check_config did not return valid: {errors!r}; nothing was changed")


def wanted_config(stable: dict) -> dict:
    """Step 4's payload: all of ``stable`` but its metadata, plus the two proxy keys."""
    return {**strip_meta(stable), "use_x_forwarded_for": True, "trusted_proxies": list(TRUSTED_PROXIES)}


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ConfigureFailed(f"revert_at {value!r} carries no timezone")
    return parsed


def wait_pending_active(client: HaClient, wanted: dict) -> tuple[dict, float]:
    """Step 5: poll until HA runs on the pending config just stored.

    Return the ``http/config`` read and the monotonic deadline (``revert_at``
    minus ``REVERT_MARGIN_SECONDS``) that steps 6 must finish before.
    """
    deadline = time.monotonic() + RESTART_WAIT_SECONDS
    created = None
    last = None
    while True:
        current = _poll_ws(client, "http/config")
        if current is not None:
            pending = current.get("pending")
            last = (current.get("active_config_type"), pending and pending.get("created_at"))
            sent = (
                pending is not None
                and pending.get("use_x_forwarded_for") is True
                and pending.get("trusted_proxies") == wanted["trusted_proxies"]
            )
            if not sent:
                raise ConfigureFailed(f"the pending config is gone or not the one sent (active={last[0]!r})")
            if pending.get("error") is not None:
                raise ConfigureFailed(
                    f"the pending config failed to apply: error={pending['error']!r} "
                    f"error_message={pending.get('error_message')!r}"
                )
            if created is None:
                created = pending.get("created_at")
                _log(f"pending config stored, created_at={created}")
            elif pending.get("created_at") != created:
                raise ConfigureFailed(
                    f"pending created_at changed from {created} to {pending.get('created_at')}: another writer"
                )
            if current.get("active_config_type") == "pending":
                if current.get("revert_at") is None:
                    raise ConfigureFailed("running on the pending config but no revert_at is scheduled")
                revert_at = _parse_time(current["revert_at"])
                remaining = (revert_at - datetime.now(UTC)).total_seconds() - REVERT_MARGIN_SECONDS
                _log(f"running on the pending config; revert_at={current['revert_at']}")
                if remaining <= 0:
                    raise ConfigureFailed(f"less than {REVERT_MARGIN_SECONDS:.0f} s left before revert_at")
                return current, time.monotonic() + remaining
        if time.monotonic() >= deadline:
            raise ConfigureFailed(
                f"not running on the pending config after {RESTART_WAIT_SECONDS:.0f} s "
                f"(last active_config_type, created_at: {last!r})"
            )
        time.sleep(POLL_SECONDS)


def forwarded_status(url: str, token: str) -> int:
    """Status of ``GET http://127.0.0.1:<port of url>/api/`` sent as if by a proxy for ``FORWARDED_FOR``.

    The request goes to the IPv4 loopback address whatever host ``url`` names,
    so the peer HA sees is the local proxy's own address.
    """
    port = urlsplit(url).port or DEFAULT_PORT
    try:
        response = requests.get(
            f"http://{LOOPBACK}:{port}{API_PATH}",
            headers={"Authorization": f"Bearer {token}", "X-Forwarded-For": FORWARDED_FOR},
            timeout=POLL_REQUEST_TIMEOUT,
        )
    except requests.RequestException as err:
        # The chain is dropped: its frames hold the headers as arguments.
        raise HaConnectionError(f"GET {API_PATH}: {type(err).__name__}: {err}") from None
    return response.status_code


def _before(deadline: float, what: str) -> None:
    if time.monotonic() >= deadline:
        raise ConfigureFailed(f"revert_at minus {REVERT_MARGIN_SECONDS:.0f} s passed before {what}")


def verify_and_promote(client: HaClient, token: str, deadline: float) -> dict:
    """Step 6, once HA has finished starting on the pending config."""
    _before(deadline, "Home Assistant was running")
    wait_running(client, deadline - time.monotonic())
    _before(deadline, "the forwarded-header check")
    status = forwarded_status(client.url, token)
    _log(f"GET {API_PATH} with X-Forwarded-For: {FORWARDED_FOR} -> {status}")
    if status != 200:
        raise ConfigureFailed(f"GET {API_PATH} with X-Forwarded-For returned {status}, expected 200")
    _before(deadline, "promote")
    _ws(client, "http/config/promote")
    current = read_config(client)
    stable = current.get("stable") or {}
    problems = []
    if current.get("pending") is not None:
        problems.append("pending is not null")
    if current.get("revert_at") is not None:
        problems.append(f"revert_at is {current['revert_at']!r}")
    if stable.get("use_x_forwarded_for") is not True or stable.get("trusted_proxies") != TRUSTED_PROXIES:
        problems.append(
            f"stable has use_x_forwarded_for={stable.get('use_x_forwarded_for')!r} "
            f"trusted_proxies={stable.get('trusted_proxies')!r}"
        )
    if problems:
        raise ConfigureFailed("after promote: " + "; ".join(problems))
    _log("promoted")
    return current


def rollback(client: HaClient) -> None:
    """Step 7: clear the pending config, restart onto stable and wait for it.

    HA refuses ``http/config/configure`` unless it is running
    (``websocket_api.py:115-122``), and the failure being rolled back may have
    come mid-restart, so the command is retried until HA is running and
    accepts it, within ``RESTART_WAIT_SECONDS``.
    """
    deadline = time.monotonic() + RESTART_WAIT_SECONDS
    result = None
    while result is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ConfigureFailed(f"rollback: configure not accepted within {RESTART_WAIT_SECONDS:.0f} s")
        wait_running(client, remaining)
        try:
            result = _ws(client, "http/config/configure", config=None)
        except HaConnectionError as err:
            _log(f"rollback: configure not delivered ({err}); retrying")
        except HaCommandError as err:
            if "not_running" not in str(err):
                raise
            _log("rollback: Home Assistant is not running yet; retrying")
        if result is None:
            time.sleep(POLL_SECONDS)
    _log(f"rollback: configure {{\"config\": null}} -> {result!r}")
    deadline = time.monotonic() + RESTART_WAIT_SECONDS
    if isinstance(result, dict) and result.get("restart") is True:
        # HA may already report stable (the failure came before its first
        # restart); wait to see the restart this call triggered begin, so the
        # stable read below is taken after it.
        wait_restart_begins(client, deadline)
    last = None
    while True:
        current = _poll_ws(client, "http/config")
        if current is not None:
            last = (current.get("active_config_type"), current.get("pending") is None)
            if last == ("stable", True):
                wait_running(client, max(0.0, deadline - time.monotonic()))
                _log("rollback: running on the stable config, no pending config")
                return
        if time.monotonic() >= deadline:
            raise ConfigureFailed(
                f"rollback: not on the stable config after {RESTART_WAIT_SECONDS:.0f} s "
                f"(last active_config_type, pending cleared: {last!r})"
            )
        time.sleep(POLL_SECONDS)


def _outcome(current: dict, updated: bool, restarted: bool) -> dict:
    stable = current.get("stable") or {}
    return {
        "updated": updated,
        "restarted": restarted,
        "use_x_forwarded_for": stable.get("use_x_forwarded_for"),
        "trusted_proxies": stable.get("trusted_proxies"),
        "active_config_type": current.get("active_config_type"),
    }


def configure(client: HaClient, token: str) -> dict:
    """Steps 1-7; return the outcome to print."""
    wait_running(client, RUNNING_WAIT_SECONDS)
    current = read_config(client)
    check_pending(current)
    if at_target(current["stable"]):
        _log("stable config already trusts the local proxies")
        return _outcome(current, updated=False, restarted=False)
    check_config(client)

    wanted = wanted_config(current["stable"])
    try:
        result = _ws(client, "http/config/configure", config=wanted)
        _log(f"configure -> {result!r}")
        if not isinstance(result, dict) or result.get("restart") is not True:
            again = read_config(client)
            if again.get("pending") is None:
                _log("configure did not restart and nothing is pending")
                return _outcome(again, updated=False, restarted=False)
            raise ConfigureFailed(f"configure returned {result!r} but a pending config is stored")
        _, deadline = wait_pending_active(client, wanted)
        return _outcome(verify_and_promote(client, token, deadline), updated=True, restarted=True)
    except (Exception, KeyboardInterrupt) as err:  # noqa: BLE001 - any failure after configure is rolled back
        _log(f"failed after configure: {type(err).__name__}: {_redact(str(err), token)}; rolling back")
        try:
            rollback(client)
        except Exception as rollback_err:  # noqa: BLE001 - reported with the original failure
            raise ConfigureFailed(
                f"{type(err).__name__}: {err}; rollback also failed: {type(rollback_err).__name__}: {rollback_err}"
            ) from None
        raise ConfigureFailed(f"rolled back after {type(err).__name__}: {err}") from None


def _redact(text: str, token: str) -> str:
    """Replace every ``REDACT_SLICE``-character run of ``token`` in ``text``."""
    if not token:
        return text
    for start in range(max(1, len(token) - REDACT_SLICE + 1)):
        piece = token[start : start + REDACT_SLICE]
        if piece:
            text = text.replace(piece, "<redacted>")
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", help="Home Assistant base URL (overrides HA_URL)")
    parser.add_argument(
        "--token",
        help="long-lived access token (overrides HA_TOKEN; visible in the process list, so prefer the env file)",
    )
    args = parser.parse_args(argv)

    token = ""
    try:
        env = load_env()
        url = args.url or require(env, "HA_URL")
        token = args.token or require(env, "HA_TOKEN")
        outcome = configure(HaClient(url, token), token)
    except Exception as err:  # noqa: BLE001 - broad on purpose: no traceback may print the token
        print(f"ha_configure_http: {type(err).__name__}: {_redact(str(err), token)}", file=sys.stderr)
        return 1

    print(json.dumps(outcome))
    return 0


if __name__ == "__main__":
    sys.exit(main())
