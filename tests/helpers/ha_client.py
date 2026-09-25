"""Authenticated Home Assistant REST and WebSocket client.

Verified against home-assistant/core tag 2026.9.3:
- REST auth is ``Authorization: Bearer <token>``; a bad token is HTTP 401
  (``homeassistant/components/http/auth.py``).
- WebSocket auth is ``auth_required`` -> ``{"type": "auth", "access_token"}``
  -> ``auth_ok`` or ``auth_invalid`` (``homeassistant/components/websocket_api/auth.py``).

A 401 or ``auth_invalid`` raises ``HaAuthError`` at once; nothing here retries.
The token is never included in a message, an exception or ``repr``.
"""

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import requests
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from helpers.env import Env, require

WEBSOCKET_PATH = "/api/websocket"
DEFAULT_TIMEOUT = 30.0
WS_MAX_MESSAGE_BYTES = 16 * 1024 * 1024
# HA persists config entries here, relative to its /config mount
# (compose.yaml mounts ${HOME_AI_DATA}/homeassistant at /config).
CONFIG_ENTRIES_STORE = Path("homeassistant") / ".storage" / "core.config_entries"
# homeassistant/config_entries.py: SAVE_DELAY = 1 (seconds) before the store is written.
STORE_WAIT_SECONDS = 10.0


class HaAuthError(RuntimeError):
    """The token was rejected: HTTP 401 or WebSocket ``auth_invalid``."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class HaHttpError(RuntimeError):
    """A REST call returned a non-2xx status other than 401."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


class HaCommandError(RuntimeError):
    """A WebSocket command returned ``success: false`` or an unexpected message."""


class HaConnectionError(RuntimeError):
    """The transport failed (refused, reset, timed out).

    Raised ``from None``: the underlying ``requests``/``urllib3``/``websockets``
    frames hold the ``Authorization`` header or the ``auth`` message as
    arguments, and pytest prints chained exceptions with their arguments.
    """


class HaClient:
    def __init__(self, url: str, token: str, timeout: float = DEFAULT_TIMEOUT):
        self.url = url.rstrip("/")
        self._token = token
        self.timeout = timeout

    @classmethod
    def from_env(cls, env: Env) -> "HaClient":
        return cls(require(env, "HA_URL"), require(env, "HA_TOKEN"))

    def __repr__(self) -> str:
        return f"HaClient(url={self.url!r}, token=<redacted>)"

    @property
    def ws_url(self) -> str:
        if self.url.startswith("https://"):
            return "wss://" + self.url[len("https://") :] + WEBSOCKET_PATH
        if self.url.startswith("http://"):
            return "ws://" + self.url[len("http://") :] + WEBSOCKET_PATH
        raise ValueError(f"HA_URL must start with http:// or https://, got {self.url!r}")

    def _request(self, method: str, path: str, body: Any = None) -> Any:
        try:
            response = requests.request(
                method,
                self.url + path,
                headers={"Authorization": f"Bearer {self._token}"},
                json=body,
                timeout=self.timeout,
            )
        except requests.RequestException as err:
            # requests' messages carry the URL, never headers; the chain is dropped
            # because its frames hold the headers as arguments.
            raise HaConnectionError(f"{method} {path}: {type(err).__name__}: {err}") from None
        if response.status_code == 401:
            raise HaAuthError(f"{method} {path}: 401 Unauthorized", status=401)
        if not response.ok:
            raise HaHttpError(
                f"{method} {path}: {response.status_code} {response.text[:500]}",
                status=response.status_code,
            )
        if not response.content:
            return None
        return response.json()

    def get(self, path: str) -> Any:
        return self._request("GET", path)

    def post(self, path: str, json: Any = None) -> Any:
        return self._request("POST", path, json)

    def delete(self, path: str) -> Any:
        return self._request("DELETE", path)

    async def ws_call(self, type: str, **payload: Any) -> Any:
        """Open a connection, authenticate, send one command and return its ``result``."""
        try:
            return await asyncio.wait_for(self._ws_call(type, payload), self.timeout)
        except (OSError, WebSocketException) as err:
            # OSError covers refused connections and TimeoutError. The chain is
            # dropped because a failure inside send() holds the auth message.
            raise HaConnectionError(f"{self.ws_url} {type}: {err.__class__.__name__}: {err}") from None

    async def _ws_call(self, type: str, payload: dict[str, Any]) -> Any:
        async with connect(self.ws_url, max_size=WS_MAX_MESSAGE_BYTES) as ws:
            first = json.loads(await ws.recv())
            if first.get("type") != "auth_required":
                raise HaCommandError(f"expected auth_required, got type={first.get('type')!r}")
            await ws.send(json.dumps({"type": "auth", "access_token": self._token}))
            reply = json.loads(await ws.recv())
            if reply.get("type") == "auth_invalid":
                raise HaAuthError(f"WebSocket auth_invalid: {reply.get('message')}")
            if reply.get("type") != "auth_ok":
                raise HaCommandError(f"expected auth_ok, got type={reply.get('type')!r}")

            await ws.send(json.dumps({"id": 1, "type": type, **payload}))
            while True:
                message = json.loads(await ws.recv())
                if message.get("id") != 1 or message.get("type") != "result":
                    continue
                if not message.get("success"):
                    raise HaCommandError(f"{type}: {message.get('error')}")
                return message.get("result")


def stored_entry_data(
    data_root: Path, entry_ids: list[str], wait: float = STORE_WAIT_SECONDS
) -> dict[str, dict[str, Any]]:
    """Return ``{entry_id: entry.data}`` for the given ids from HA's persisted store.

    HA 2026.9.3 does not expose an entry's ``data`` over REST or WebSocket
    (``ConfigEntry.as_json_fragment`` in ``homeassistant/config_entries.py``),
    so this is the only place an entry's host and port are visible. The store is
    written ``SAVE_DELAY`` seconds after a change, so this polls until every id
    is present and raises if one is still missing after ``wait`` seconds.
    """
    path = Path(data_root) / CONFIG_ENTRIES_STORE
    wanted = set(entry_ids)
    deadline = time.monotonic() + wait
    while True:
        stored = {entry["entry_id"]: entry for entry in json.loads(path.read_text())["data"]["entries"]}
        missing = sorted(wanted - stored.keys())
        if not missing:
            return {entry_id: dict(stored[entry_id]["data"]) for entry_id in wanted}
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"{path}: entries {missing} not found after {wait:.0f} s. This store must "
                "belong to the Home Assistant being queried (HOME_AI_DATA and HA_URL/--url "
                "must name the same instance)."
            )
        time.sleep(0.5)
