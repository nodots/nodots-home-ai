#!/usr/bin/env python3
"""Add the Anthropic integration to Home Assistant from ANTHROPIC_API_KEY, idempotently.

If an ``anthropic`` config entry exists, leave its key alone: the key cannot be
read back through the API, so rotation is done by hand in HA. Otherwise run the
``anthropic`` user flow with ``{"api_key"}`` and require ``create_entry``. In
both cases wait up to 60 s for the entry to reach ``loaded`` and for its
``conversation`` entity to be registered.

Then make the entry's single ``conversation`` subentry answer-only, with web search:

1. Read: open the subentry's reconfigure flow and take ``prompt``,
   ``llm_hass_api`` and ``recommended`` from the ``init`` form's
   ``suggested_value``s. Only if those already match ``INIT`` (no
   ``llm_hass_api``), submit them back unchanged, take the ``additional``
   form's suggested values, submit those back unchanged, and take the
   ``model`` form's. Delete the flow wherever the read stopped: no step but
   ``model``'s submit stores anything.
2. If every value read equals ``TARGET`` and ``llm_hass_api`` is absent, change
   nothing (``updated: false``).
3. Otherwise open the flow again and submit ``INIT`` (no ``llm_hass_api`` key),
   ``ADDITIONAL`` and ``MODEL``, requiring the ``additional`` and ``model``
   forms in turn and the last submit to end ``reconfigure_successful``
   (``updated: true``). Each step's form must carry every field the script
   submits to it; otherwise the flow is cancelled before that step is
   submitted. The prompt is written, never appended.
4. In both cases wait up to 60 s for the entry to be ``loaded`` and the
   conversation entity's state attribute ``supported_features`` to lack
   ``CONTROL`` (bit 1).

``MODEL`` is the integration's defaults (``anthropic/const.py:40-53``) with
``web_search`` on. The entity reads ``DEFAULT | subentry.data``
(``anthropic/entity.py:924``), so writing the defaults explicitly changes only
web search. Web search is billed per search on top of tokens.

Print one JSON object on stdout: ``entry_id``, ``title``, ``created``,
``state``, ``conversation_entity`` (the ``conversation.*`` entity of the
``anthropic`` platform for that entry; its ``ai_task.*`` entity is ignored) and
``updated``. Diagnostics go to stderr.

The script never deletes a config entry or a subentry. The only ``DELETE`` it
sends is the cancellation of a flow it opened itself.

The key is read only from ``${HOME_AI_DATA}/.env`` or the environment, through
``helpers.env``; there is no flag for it. It is sent only in the flow's
``api_key`` step, and every message this script prints has it replaced by
``<redacted>``. HA's entry store under the data root is never opened.

Exit status is non-zero if the key is missing, HA rejects it
(``authentication_error``), the flow ends in anything other than
``create_entry``, more than one ``anthropic`` entry exists, the loaded entry has
more than one conversation entity (reported at once, naming them), the entry
is not ``loaded`` with a conversation entity within 60 s, the entry has other
than one ``conversation`` subentry, the reconfigure flow aborts (for example
``entry_not_loaded``) or ends in anything other than
``reconfigure_successful``, or the state still carries ``CONTROL`` after 60 s.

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
  entity per ``conversation`` subentry (:18-31); the entity sets ``CONTROL``
  when the subentry's ``llm_hass_api`` is truthy (:47-50).
- ``homeassistant/components/config/config_entries.py``: ``POST
  /api/config/config_entries/subentries/flow`` with ``handler: [entry_id,
  "conversation"]`` starts a subentry flow (:312-335); adding ``subentry_id``
  makes it a reconfigure flow (:340-346); ``/subentries/flow/<flow_id>`` takes
  ``POST`` and ``DELETE`` (:348-360, ``helpers/data_entry_flow.py:113-135``).
  WebSocket ``config_entries/subentries/list`` returns id, type and title, never
  data (:757-784).
- ``homeassistant/components/anthropic/config_flow.py``: reconfigure copies the
  subentry's data into the flow's options (:215-220); the ``init`` step aborts
  ``entry_not_loaded`` unless the entry is loaded (:226-228); its form carries
  every option as a ``suggested_value`` (:299-305, ``data_entry_flow.py:668-703``);
  a submitted ``llm_hass_api`` of ``None`` is dropped (:274-275); with
  ``recommended`` true the subentry's data is replaced by the submitted input
  and the flow aborts ``reconfigure_successful`` (:277-288,
  ``config_entries.py:3814-3840``), with no further step. With ``recommended``
  false it goes on to the ``additional`` step (:289-297).

Verified against the NUC10's Home Assistant 2026.10.4,
``homeassistant/components/anthropic/``:
- ``config_flow.py:289-297``: with ``recommended`` false the input updates the
  flow's options, an unsubmitted ``llm_hass_api`` is dropped from them, and the
  flow shows ``additional``. ``:307-365``: ``additional`` takes ``chat_model``
  and ``prompt_caching``, re-shows itself with ``errors.chat_model``
  (``model_not_found``, ``api_error``) when the model cannot be looked up, and
  otherwise shows ``model``. ``:367-536``: ``model`` offers ``max_tokens``,
  ``thinking_budget`` (a model with budget thinking, as Haiku 4.5),
  ``code_execution``, ``web_search``, ``web_search_max_uses``,
  ``user_location``, ``web_fetch`` and ``web_fetch_max_uses``; its submit
  stores the options as the subentry's data and aborts ``reconfigure_successful``.
  With ``user_location`` false no location is looked up (:507-512).
- ``entity.py:1028-1055``: ``web_search`` adds the ``web_search`` server tool
  (``web_search_20250305`` while code execution is off) with ``max_uses``.
- ``homeassistant/config_entries.py``: a changed subentry fires the entry's
  update listeners and sets ``modified_at``; an unchanged one does neither
  (:2717-2762, :2676-2687). ``homeassistant/components/anthropic/__init__.py``
  registers a listener that reloads the entry (:38, :62-66).
- ``homeassistant/helpers/llm.py``: ``DEFAULT_INSTRUCTIONS_PROMPT`` (:50-53).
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
from helpers.ha_client import HaClient, HaHttpError

DOMAIN = "anthropic"
KEY_NAME = "ANTHROPIC_API_KEY"
ENTRY_PATH = "/api/config/config_entries/entry"
FLOW_PATH = "/api/config/config_entries/flow"
REGISTRY_LIST = "config/entity_registry/list"
SUBENTRIES_LIST = "config_entries/subentries/list"
SUBENTRY_FLOW_PATH = "/api/config/config_entries/subentries/flow"
STATES_PATH = "/api/states/"
SUBENTRY_TYPE = "conversation"
# conversation.ConversationEntityFeature.CONTROL
CONTROL = 1
LOADED = "loaded"

# homeassistant/helpers/llm.py:50-53, DEFAULT_INSTRUCTIONS_PROMPT at tag 2026.9.3,
# pinned so that the prompt this script writes does not change with HA.
HA_DEFAULT_INSTRUCTIONS_PROMPT = (
    "You are a voice assistant for Home Assistant.\n"
    "Answer questions about the world truthfully.\n"
    "Respond simply and to the point in plain text.\n"
)
SPOKEN_ANSWER_SUFFIX = (
    "\nAnswer in one or two short sentences suitable for speaking aloud. Do not use lists or markdown."
)
PROMPT = HA_DEFAULT_INSTRUCTIONS_PROMPT + SPOKEN_ANSWER_SUFFIX
# What each step of the subentry flow is sent. ``MODEL`` is anthropic/const.py:40-53's
# DEFAULT at HA 2026.10.4 with web_search on, pinned so the stored data does not
# change with HA.
INIT = {"prompt": PROMPT, "recommended": False}
ADDITIONAL = {"chat_model": "claude-haiku-4-5", "prompt_caching": "prompt"}
MODEL = {
    "max_tokens": 3000,
    "thinking_budget": 1024,
    "code_execution": False,
    "web_search": True,
    "web_search_max_uses": 5,
    "user_location": False,
    "web_fetch": False,
    "web_fetch_max_uses": 5,
}
TARGET = {**INIT, **ADDITIONAL, **MODEL}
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
    timeout = client.timeout
    try:
        return _poll_loaded(client, entry_id)
    finally:
        client.timeout = timeout


def _poll_loaded(client: HaClient, entry_id: str) -> tuple[str, str]:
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


def _conversation_subentry(client: HaClient, entry_id: str) -> str:
    subentries = asyncio.run(client.ws_call(SUBENTRIES_LIST, entry_id=entry_id))
    ids = sorted(s["subentry_id"] for s in subentries if s.get("subentry_type") == SUBENTRY_TYPE)
    if len(ids) != 1:
        # Which subentry to change is not decidable here.
        raise FlowFailed(f"entry {entry_id} has {len(ids)} {SUBENTRY_TYPE} subentries, expected one: {ids}")
    return ids[0]


def _cancel_subentry_flow(client: HaClient, flow_id: str) -> None:
    """Cancel a subentry flow this script opened; a failure must not hide the original error."""
    try:
        client.delete(f"{SUBENTRY_FLOW_PATH}/{flow_id}")
    except RuntimeError as err:
        print(f"ha_add_anthropic: cancelling subentry flow {flow_id} failed: {type(err).__name__}", file=sys.stderr)


def _open_reconfigure(client: HaClient, entry_id: str, subentry_id: str) -> dict:
    """Start the subentry's reconfigure flow and require its ``init`` form."""
    form = client.post(SUBENTRY_FLOW_PATH, {"handler": [entry_id, SUBENTRY_TYPE], "subentry_id": subentry_id})
    kind = form.get("type")
    flow_id = form.get("flow_id")
    if kind == "form" and form.get("step_id") == "init" and flow_id:
        return form
    if kind not in ("abort", "create_entry") and flow_id:
        _cancel_subentry_flow(client, flow_id)
    raise FlowFailed(
        f"reconfigure flow for subentry {subentry_id} returned type={kind!r} "
        f"step_id={form.get('step_id')!r} reason={form.get('reason')!r}"
    )


INIT_FIELDS = ("prompt", "llm_hass_api", "recommended")


def _suggested_values(form: dict, required: tuple[str, ...] | list[str]) -> dict:
    """``{field: suggested_value}`` for the form's fields that carry one.

    ``required`` are the fields the form must have: without them the read-back
    cannot say what the subentry holds, and the write would send a key the
    step's schema rejects.
    """
    fields = {field.get("name"): field for field in form.get("data_schema") or []}
    missing = sorted(set(required) - fields.keys())
    if missing:
        raise FlowFailed(
            f"{form.get('step_id')} form has no field(s) {missing}; fields={sorted(map(str, fields))}"
        )
    return {
        name: field["description"]["suggested_value"]
        for name, field in fields.items()
        if "suggested_value" in (field.get("description") or {})
    }


def _submit_step(client: HaClient, flow_id: str, data: dict, expect_step: str) -> dict:
    """Submit ``data`` and require the form of ``expect_step`` back; raise otherwise."""
    result = client.post(f"{SUBENTRY_FLOW_PATH}/{flow_id}", data)
    if result.get("type") == "form" and result.get("step_id") == expect_step:
        return result
    raise FlowFailed(
        f"reconfigure submit ended type={result.get('type')!r} step_id={result.get('step_id')!r} "
        f"reason={result.get('reason')!r} errors={result.get('errors')!r}, expected the {expect_step} form"
    )


def _init_at_target(values: dict) -> bool:
    # Any suggested llm_hass_api, even an empty list, counts as not answer-only:
    # the form filters unknown APIs out (config_flow.py:237-243) while the entity
    # reads the stored value (conversation.py:47-50).
    return "llm_hass_api" not in values and all(values.get(k) == v for k, v in INIT.items())


def read_subentry(client: HaClient, entry_id: str, subentry_id: str) -> dict:
    """The subentry's values as the reconfigure flow's forms suggest them; the flow is deleted.

    The ``additional`` and ``model`` forms are read only when the ``init`` form
    already matches ``INIT``: reaching them means submitting ``init`` and
    ``additional``, which stores nothing, and each is sent back exactly the
    values it suggested.
    """
    form = _open_reconfigure(client, entry_id, subentry_id)
    flow_id = form["flow_id"]
    try:
        values = _suggested_values(form, INIT_FIELDS)
        if _init_at_target(values):
            form = _submit_step(client, flow_id, {k: values[k] for k in INIT}, "additional")
            additional = _suggested_values(form, list(ADDITIONAL))
            values.update(additional)
            if all(k in additional for k in ADDITIONAL):
                form = _submit_step(client, flow_id, {k: additional[k] for k in ADDITIONAL}, "model")
                values.update(_suggested_values(form, list(MODEL)))
    except Exception:
        _cancel_subentry_flow(client, flow_id)
        raise
    client.delete(f"{SUBENTRY_FLOW_PATH}/{flow_id}")
    return values


def at_target(values: dict) -> bool:
    return "llm_hass_api" not in values and all(values.get(k) == v for k, v in TARGET.items())


def write_subentry(client: HaClient, entry_id: str, subentry_id: str) -> None:
    """Set the subentry's data through ``init``, ``additional`` and ``model`` to ``TARGET``."""
    form = _open_reconfigure(client, entry_id, subentry_id)
    flow_id = form["flow_id"]
    try:
        _suggested_values(form, INIT_FIELDS)
        # No llm_hass_api key: config_flow.py:290-295 drops it from the options.
        form = _submit_step(client, flow_id, INIT, "additional")
        _suggested_values(form, list(ADDITIONAL))
        form = _submit_step(client, flow_id, ADDITIONAL, "model")
        _suggested_values(form, list(MODEL))
        result = client.post(f"{SUBENTRY_FLOW_PATH}/{flow_id}", MODEL)
    except Exception:
        # A re-shown form, a missing field, a 400 schema error or a 5xx leaves the
        # flow in progress; cancel it.
        _cancel_subentry_flow(client, flow_id)
        raise
    kind = result.get("type")
    if kind == "abort" and result.get("reason") == "reconfigure_successful":
        return
    if kind not in ("abort", "create_entry"):
        _cancel_subentry_flow(client, flow_id)
    raise FlowFailed(
        f"reconfigure submit ended type={kind!r} step_id={result.get('step_id')!r} "
        f"reason={result.get('reason')!r} errors={result.get('errors')!r}"
    )


def _entry_state(client: HaClient, entry_id: str) -> str | None:
    entry = next((e for e in _entries(client) if e["entry_id"] == entry_id), None)
    return entry["state"] if entry else None


def _entity_state(client: HaClient, entity: str) -> dict | None:
    """``entity``'s state object, or ``None`` while it is absent (as during a reload)."""
    try:
        return client.get(f"{STATES_PATH}{entity}")
    except HaHttpError as err:
        if err.status != 404:
            raise
        return None


def _wait_answer_only(client: HaClient, entry_id: str, entity: str, stale_updated: str | None) -> int:
    """Poll until the entry is ``loaded`` and ``entity``'s state lacks ``CONTROL``; return its features.

    ``stale_updated`` is the state's ``last_updated`` read before a write, or
    ``None`` when nothing was written. After a write the state must also be a
    new one: the reload removes and re-adds the entity, and until then the old
    state may already lack ``CONTROL`` (a prompt-only change) while the old
    subentry data is still in use.
    """
    timeout = client.timeout
    try:
        return _poll_answer_only(client, entry_id, entity, stale_updated)
    finally:
        client.timeout = timeout


def _poll_answer_only(client: HaClient, entry_id: str, entity: str, stale_updated: str | None) -> int:
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        client.timeout = max(1.0, min(POLL_REQUEST_TIMEOUT, deadline - time.monotonic()))
        state = _entry_state(client, entry_id)
        current = _entity_state(client, entity) if state == LOADED else None
        features = current["attributes"].get("supported_features") if current else None
        # While the entry is unloaded HA leaves a placeholder state: "unavailable",
        # attribute "restored", the registry's old supported_features and a new
        # last_updated (helpers/entity.py:1483-1502, entity_registry.py:443-468).
        live = (
            current is not None
            and current.get("state") != "unavailable"
            and not current["attributes"].get("restored")
        )
        fresh = live and (stale_updated is None or current.get("last_updated") != stale_updated)
        if fresh and isinstance(features, int) and not features & CONTROL:
            # Re-read the entry: it must still be loaded after the state was read,
            # so a reload that started in between is not taken for its end.
            state = _entry_state(client, entry_id)
            if state == LOADED:
                return features
        if time.monotonic() >= deadline:
            raise FlowFailed(
                f"{entity} not answer-only after {WAIT_SECONDS:.0f} s: entry state={state!r} "
                f"supported_features={features!r} live={live} reloaded={fresh}"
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
    token = ""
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
        entry_id = outcome["entry_id"]
        state, entity = _wait_loaded(client, entry_id)
        action = "created" if outcome["created"] else "exists"
        print(f"{DOMAIN} {action} {entry_id} ({outcome['title']}) {state} {entity}", file=sys.stderr)

        subentry_id = _conversation_subentry(client, entry_id)
        updated = not at_target(read_subentry(client, entry_id, subentry_id))
        stale_updated = None
        if updated:
            before = _entity_state(client, entity)
            stale_updated = before.get("last_updated") if before else None
            write_subentry(client, entry_id, subentry_id)
        features = _wait_answer_only(client, entry_id, entity, stale_updated)
        change = "written" if updated else "already answer-only"
        print(f"{SUBENTRY_TYPE} subentry {subentry_id} {change}; {entity} supported_features={features}", file=sys.stderr)
        outcome["updated"] = updated
    except Exception as err:  # noqa: BLE001 - broad on purpose: no traceback may print the key
        # Every failure ends here and only its type and message are printed,
        # with the key and the token replaced: no traceback, no chained exception, no locals.
        message = _redact(_redact(str(err), key), token)
        print(f"ha_add_anthropic: {type(err).__name__}: {message}", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "entry_id": outcome["entry_id"],
                "title": outcome["title"],
                "created": outcome["created"],
                "state": state,
                "conversation_entity": entity,
                "updated": outcome["updated"],
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
