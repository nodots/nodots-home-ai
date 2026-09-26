#!/usr/bin/env python3
"""Add the Anthropic integration to Home Assistant from ANTHROPIC_API_KEY, idempotently.

If an ``anthropic`` config entry exists, report it and change nothing: the key
cannot be read back through the API, so rotation is done by hand in HA.
Otherwise run the ``anthropic`` user flow with ``{"api_key"}`` and require
``create_entry``. In both cases wait up to 60 s for the entry to reach
``loaded`` and for its ``conversation`` entity to be registered, then print one
JSON object on stdout: ``entry_id``, ``title``, ``created``, ``state`` and
``conversation_entity`` (the ``conversation.*`` entity of the ``anthropic``
platform for that entry; its ``ai_task.*`` entity is ignored). Diagnostics go
to stderr.

The key is read only from ``${HOME_AI_DATA}/.env`` or the environment, through
``helpers.env``; there is no flag for it. It is sent only in the flow's
``api_key`` step, and every message this script prints has it replaced by
``<redacted>``. HA's entry store under the data root is never opened.

Exit status is non-zero if the key is missing, HA rejects it
(``authentication_error``), the flow ends in anything other than
``create_entry``, more than one ``anthropic`` entry exists, the loaded entry has
more than one conversation entity (reported at once, naming them), or the entry
is not ``loaded`` with a conversation entity within 60 s.

Two runs started at the same moment can both pass HA's same-key check before
either creates its entry; the next run then finds two entries and exits
non-zero naming both, and one is removed by hand.

Verified against home-assistant/core tag 2026.9.3:
- ``homeassistant/components/anthropic/config_flow.py``: the user step's schema
  is ``api_key`` only (:74-78); the key is checked with ``models.list`` (:91-97);
  a 401 body with ``error.type == "authentication_error"`` re-shows the form
  with ``errors.base = "authentication_error"`` (:121-128, :156-163), which
  leaves the flow in progress; success creates the entry titled ``Claude`` with
  a ``conversation`` and an ``ai_task_data`` subentry (:137-154). The flow
  aborts ``already_configured`` only when the same key is already stored (:114).
- ``homeassistant/components/config/config_entries.py``: ``POST
  /api/config/config_entries/flow`` starts a flow (:177-197), ``POST`` and
  ``DELETE`` on ``/flow/<flow_id>`` submit a step and cancel it (:235-255,
  ``helpers/data_entry_flow.py:112-135``); a ``create_entry`` response carries
  the entry's JSON fragment, never its ``data`` (:157-169).
- ``homeassistant/config_entries.py``: the entry fragment carries ``state``
  (:659-685); state values at :147-165.
- ``homeassistant/components/anthropic/conversation.py``: one conversation
  entity per ``conversation`` subentry (:18-31).
"""

import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))

from helpers.env import load_env, require
from helpers.ha_client import HaClient

DOMAIN = "anthropic"
KEY_NAME = "ANTHROPIC_API_KEY"
ENTRY_PATH = "/api/config/config_entries/entry"
FLOW_PATH = "/api/config/config_entries/flow"
REGISTRY_LIST = "config/entity_registry/list"
LOADED = "loaded"
WAIT_SECONDS = 60.0
POLL_SECONDS = 1.0
# Per-request timeout while polling, so one slow call cannot stretch the 60 s wait.
POLL_REQUEST_TIMEOUT = 10.0
# Any run of this many characters of the key in a message is redacted.
REDACT_SLICE = 8


class FlowFailed(RuntimeError):
    pass


def _cancel_flow(client: HaClient, flow_id: str) -> None:
    """Cancel a flow left in progress; a failure here must not hide the original error."""
    try:
        client.delete(f"{FLOW_PATH}/{flow_id}")
    except RuntimeError as err:
        print(f"ha_add_anthropic: cancelling flow {flow_id} failed: {type(err).__name__}", file=sys.stderr)


def _entries(client: HaClient) -> list[dict]:
    entries = client.get(f"{ENTRY_PATH}?domain={DOMAIN}")
    # The domain filter is server-side; re-check it so an ignored filter can
    # never make another integration's entry count as ours.
    return [entry for entry in entries if entry["domain"] == DOMAIN]


def _only_entry(client: HaClient) -> dict | None:
    entries = _entries(client)
    if len(entries) > 1:
        ids = [entry["entry_id"] for entry in entries]
        raise FlowFailed(f"{len(entries)} {DOMAIN} entries exist, expected at most one: {ids}")
    return entries[0] if entries else None


def _create(client: HaClient, key: str) -> dict:
    form = client.post(FLOW_PATH, {"handler": DOMAIN})
    flow_id = form.get("flow_id")
    if form.get("type") != "form" or form.get("step_id") != "user" or not flow_id:
        raise FlowFailed(
            f"flow start returned type={form.get('type')!r} step_id={form.get('step_id')!r} "
            f"reason={form.get('reason')!r}"
        )

    try:
        result = client.post(f"{FLOW_PATH}/{flow_id}", {"api_key": key})
    except RuntimeError:
        # A 400 schema error or a 5xx leaves the flow in progress; cancel it.
        _cancel_flow(client, flow_id)
        raise
    kind = result.get("type")
    if kind == "create_entry":
        entry = result["result"]
        return {"entry_id": entry["entry_id"], "title": entry["title"], "created": True}
    if kind == "abort" and result.get("reason") == "already_configured":
        # Another run created the entry with this key between our listing and our submit.
        entry = _only_entry(client)
        if entry is None:
            raise FlowFailed("flow aborted already_configured but no anthropic entry exists")
        return {"entry_id": entry["entry_id"], "title": entry["title"], "created": False}

    errors = result.get("errors") or {}
    if kind == "form":
        # A re-shown form leaves the flow in progress; cancel it so no
        # half-finished flow is left behind.
        _cancel_flow(client, flow_id)
    if kind == "form" and errors.get("base") == "authentication_error":
        raise FlowFailed(
            f"{KEY_NAME} is invalid: Anthropic rejected it (errors.base=authentication_error). "
            "No entry was created."
        )
    raise FlowFailed(f"flow ended type={kind!r} reason={result.get('reason')!r} errors={errors!r}")


def _conversation_entities(client: HaClient, entry_id: str) -> list[str]:
    registry = asyncio.run(client.ws_call(REGISTRY_LIST))
    return sorted(
        item["entity_id"]
        for item in registry
        if item.get("platform") == DOMAIN
        and item.get("config_entry_id") == entry_id
        and item["entity_id"].split(".", 1)[0] == "conversation"
    )


def _wait_loaded(client: HaClient, entry_id: str) -> tuple[str, str]:
    """Poll until the entry is ``loaded`` with one conversation entity; return (state, entity)."""
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        client.timeout = max(1.0, min(POLL_REQUEST_TIMEOUT, deadline - time.monotonic()))
        entry = next((e for e in _entries(client) if e["entry_id"] == entry_id), None)
        state = entry["state"] if entry else None
        entities = _conversation_entities(client, entry_id) if state == LOADED else []
        if state == LOADED and len(entities) == 1:
            return state, entities[0]
        if len(entities) > 1:
            # A user-added second conversation subentry: which one to report is
            # not decidable here, and waiting will not change it.
            raise FlowFailed(f"entry {entry_id} has {len(entities)} conversation entities: {entities}")
        if time.monotonic() >= deadline:
            reason = entry.get("reason") if entry else None
            raise FlowFailed(
                f"entry {entry_id} not ready after {WAIT_SECONDS:.0f} s: state={state!r} "
                f"reason={reason!r} conversation entities={entities}"
            )
        time.sleep(POLL_SECONDS)


def _redact(text: str, key: str) -> str:
    """Replace every ``REDACT_SLICE``-character run of ``key`` in ``text``.

    Whole-key replacement is not enough: an error message may carry a response
    body cut at a fixed length, which can end part-way through the key.
    """
    if not key:
        return text
    for start in range(max(1, len(key) - REDACT_SLICE + 1)):
        piece = key[start : start + REDACT_SLICE]
        if piece:
            text = text.replace(piece, "<redacted>")
    return text


def _load_env():
    """``load_env`` whose parse errors name the file and line, never the line's text.

    ``helpers.env`` quotes a malformed line in its message; a key that wrapped
    onto a second line would be printed from there.
    """
    try:
        return load_env()
    except ValueError as err:
        match = re.match(r"^(.*?: line \d+)", str(err))
        where = match.group(1) if match else "the env file"
        raise FlowFailed(f"{where} is not KEY=VALUE (line text withheld)") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", help="Home Assistant base URL (overrides HA_URL)")
    parser.add_argument("--token", help="long-lived access token (overrides HA_TOKEN)")
    args = parser.parse_args(argv)

    key = ""
    try:
        env = _load_env()
        try:
            key = require(env, KEY_NAME)
        except RuntimeError as err:
            raise FlowFailed(f"{err} The key is placed on the host by package C0.0.") from None
        url = args.url or require(env, "HA_URL")
        token = args.token or require(env, "HA_TOKEN")
        client = HaClient(url, token)

        existing = _only_entry(client)
        if existing is not None:
            outcome = {"entry_id": existing["entry_id"], "title": existing["title"], "created": False}
        else:
            outcome = _create(client, key)
        state, entity = _wait_loaded(client, outcome["entry_id"])
        action = "created" if outcome["created"] else "exists"
        print(f"{DOMAIN} {action} {outcome['entry_id']} ({outcome['title']}) {state} {entity}", file=sys.stderr)
    except Exception as err:  # noqa: BLE001 - broad on purpose: no traceback may print the key
        # Every failure ends here and only its type and message are printed,
        # with the key replaced: no traceback, no chained exception, no locals.
        print(f"ha_add_anthropic: {type(err).__name__}: {_redact(str(err), key)}", file=sys.stderr)
        return 1

    print(json.dumps({**outcome, "state": state, "conversation_entity": entity}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
