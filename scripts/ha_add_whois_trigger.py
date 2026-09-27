#!/usr/bin/env python3
"""Forward "who is ..." questions to the Claude conversation agent through a sentence-trigger automation.

Home Assistant's builtin sentence ``who is [<in>] [<the>] {zone:state}``
(``HassGetState``) matches any "who is ..." question, because the ``zone`` list
is a wildcard, so the ``Claude`` pipeline answers it locally ("Not any") before
the agent is asked. Sentence triggers run before local intents, so an
automation with a ``conversation`` trigger on "who is {question}" and "who's
{question}" that calls ``conversation.process`` on the Claude agent, and
returns its answer with ``set_conversation_response``, makes those questions
reach Claude while ``prefer_local_intents`` stays on and the agent stays
answer-only.

Sentence triggers also run for HA's own agent
(conversation/default_agent.py:476-488), so the actions are a ``choose`` on
``trigger.user_input.agent_id``, which the pipeline sets to its own agent's id
(assist_pipeline/pipeline.py:1209-1218; ``conversation.claude_conversation`` on
the ``Claude`` pipeline, observed in a trace). Only the Claude agent's id
forwards the question; any other agent, such as ``Local``'s, is answered "I
can only answer that on the Claude pipeline." with no service call, so
``Local`` stays offline.

Steps:

1. Resolve the Claude conversation entity as ``scripts/ha_add_anthropic.py``
   does: the single ``anthropic`` config entry, ``loaded``, and the single
   ``conversation.*`` entity of the ``anthropic`` platform registered to that
   entry. Anything else (no entry, several entries, not loaded, zero or
   several such entities) exits non-zero before any automation is written.
2. ``GET /api/config/automation/config/<AUTOMATION_ID>``. A 404 means the
   automation is absent (``created: true``); a stored config that differs in
   any key from ``{"id": AUTOMATION_ID, **payload}`` is drift
   (``updated: true``); an equal one changes nothing.
3. On create or update, ``POST`` the payload to the same path. HA validates it,
   writes ``automations.yaml`` itself and reloads that automation.
4. In every case, wait up to 60 s for an ``automation.*`` state whose ``id``
   attribute is ``AUTOMATION_ID``, whose state is ``on``, and whose loaded
   config (WebSocket ``automation/config``) equals the stored one. While HA
   reloads a changed automation it removes the entity before re-adding it, so
   a ``not_found`` from ``automation/config`` during the wait is polled past.

Prints one JSON object on stdout: ``automation_id``, ``entity_id``,
``agent_id``, ``created`` and ``updated``. Diagnostics go to stderr. The token
is never printed. The only file this script reads is ``${HOME_AI_DATA}/.env``,
and it writes none: HA's config API is the only writer of ``automations.yaml``.

Verified against Home Assistant 2026.9.3 (the NUC's container,
/usr/src/homeassistant/homeassistant/):
- components/config/automation.py:42-51: the view is ``/api/config/automation/
  config/{config_key}`` with ``async_validate_config_item`` as its validator
  and a post-write hook that calls ``automation.reload`` with ``id`` (:23-29).
  :59-99: a write replaces the whole item with ``{"id": config_key, **body}``.
- components/config/view.py:86-96: ``GET`` returns the stored item or 404;
  :99-139: ``POST`` validates (400 on an invalid config), writes the file and
  schedules the hook without awaiting it, then returns ``{"result": "ok"}``.
- config.py:44, :61: the path is ``automations.yaml``, included by
  ``automation: !include automations.yaml``.
- components/automation/__init__.py:333-338: the entity's state carries its
  config id as the ``id`` attribute; :1248-1269: WebSocket ``automation/config``
  returns ``{"config": raw_config}``; automation/config.py:102, :185: the raw
  config is the stored item as read. :1206-1223: reloading one changed
  automation removes its entity, then adds a new one.
- components/conversation/trigger.py:77-88: ``command`` sentences are
  validated (no punctuation, parseable); :132-155: ``trigger.sentence`` is the
  input text, and the run's ``conversation_response`` is the reply.
  conversation/default_agent.py:1483-1491: ``{question}`` is a wildcard.
- components/assist_pipeline/pipeline.py:1237-1251: sentence triggers run
  before local intents (:1262-1277).
- components/conversation/__init__.py:94-101, :279-296: ``conversation.process``
  takes ``agent_id`` and ``text`` and returns ``ConversationResult.as_dict()``
  (models.py:82-88), whose ``response.speech.plain.speech`` is the answer
  (helpers/intent.py:1447-1478).
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR.parent / "tests"))
sys.path.insert(0, str(SCRIPTS_DIR))

import ha_add_anthropic as anthropic
from helpers.env import require
from helpers.ha_client import HaClient, HaCommandError, HaHttpError

AUTOMATION_ID = "home_ai_whois_to_claude"
CONFIG_PATH = f"/api/config/automation/config/{AUTOMATION_ID}"
STATES_PATH = "/api/states"
AUTOMATION_CONFIG_WS = "automation/config"
LOCAL_REPLY = "I can only answer that on the Claude pipeline."
WAIT_SECONDS = 60.0
POLL_SECONDS = 1.0
POLL_REQUEST_TIMEOUT = 10.0


class TriggerFailed(RuntimeError):
    pass


def payload(agent_id: str) -> dict:
    """The automation, as posted to HA's config API (HA adds ``id``).

    Only a run whose calling agent is the Claude agent forwards the question;
    any other agent (``Local``'s ``conversation.home_assistant``) gets
    ``LOCAL_REPLY`` and no service is called, so ``Local`` stays offline.
    """
    return {
        "alias": "Who-is questions to Claude",
        "mode": "parallel",
        "triggers": [
            {
                "trigger": "conversation",
                "command": ["who is {question}", "who's {question}"],
            }
        ],
        "actions": [
            {
                "choose": [
                    {
                        "conditions": [
                            {
                                "condition": "template",
                                "value_template": f"{{{{ trigger.user_input.agent_id == '{agent_id}' }}}}",
                            }
                        ],
                        "sequence": [
                            {
                                "action": "conversation.process",
                                "data": {"agent_id": agent_id, "text": "{{ trigger.sentence }}"},
                                "response_variable": "answer",
                            },
                            {"set_conversation_response": "{{ answer.response.speech.plain.speech }}"},
                        ],
                    }
                ],
                "default": [{"set_conversation_response": LOCAL_REPLY}],
            }
        ],
    }


def resolve_agent(client: HaClient) -> str:
    """The Claude conversation entity, resolved with ``ha_add_anthropic.py``'s own functions."""
    entry = anthropic._only_entry(client)
    if entry is None:
        raise TriggerFailed(
            "no anthropic config entry, so there is no Claude conversation agent; run ha_add_anthropic.py first"
        )
    if entry["state"] != anthropic.LOADED:
        raise TriggerFailed(
            f"anthropic entry {entry['entry_id']} is {entry['state']!r}, not {anthropic.LOADED!r}; "
            "its conversation agent cannot answer"
        )
    entities = anthropic._conversation_entities(client, entry["entry_id"])
    if len(entities) != 1:
        raise TriggerFailed(
            f"anthropic entry {entry['entry_id']} has {len(entities)} conversation entities, expected one: {entities}"
        )
    return entities[0]


def stored_config(client: HaClient) -> dict | None:
    try:
        return client.get(CONFIG_PATH)
    except HaHttpError as err:
        if err.status != 404:
            raise
        return None


def _automation_entity(client: HaClient) -> dict | None:
    matches = [
        state
        for state in client.get(STATES_PATH)
        if state["entity_id"].split(".", 1)[0] == "automation" and state["attributes"].get("id") == AUTOMATION_ID
    ]
    if len(matches) > 1:
        raise TriggerFailed(f"{len(matches)} automation entities have id {AUTOMATION_ID!r}: "
                            f"{[m['entity_id'] for m in matches]}")
    return matches[0] if matches else None


def wait_loaded(client: HaClient, wanted: dict) -> str:
    """Poll until the automation is loaded, ``on``, with config ``wanted``; return its entity id."""
    timeout = client.timeout
    deadline = time.monotonic() + WAIT_SECONDS
    try:
        while True:
            client.timeout = max(1.0, min(POLL_REQUEST_TIMEOUT, deadline - time.monotonic()))
            entity = _automation_entity(client)
            loaded = None
            if entity is not None:
                try:
                    loaded = asyncio.run(client.ws_call(AUTOMATION_CONFIG_WS, entity_id=entity["entity_id"]))["config"]
                except HaCommandError as err:
                    # A reload removes a changed automation before re-adding it
                    # (automation/__init__.py:1218-1221): the entity listed a moment
                    # ago can be not_found now. Keep polling.
                    print(f"{entity['entity_id']} not readable yet: {err}", file=sys.stderr)
                if entity["state"] == "on" and loaded == wanted:
                    return entity["entity_id"]
            if time.monotonic() >= deadline:
                raise TriggerFailed(
                    f"automation {AUTOMATION_ID!r} not loaded as written after {WAIT_SECONDS:.0f} s: "
                    f"entity={entity['entity_id'] if entity else None!r} "
                    f"state={entity['state'] if entity else None!r} config matches={loaded == wanted}"
                )
            time.sleep(POLL_SECONDS)
    finally:
        client.timeout = timeout


def ensure_trigger(client: HaClient) -> dict:
    agent_id = resolve_agent(client)
    body = payload(agent_id)
    wanted = {"id": AUTOMATION_ID, **body}
    current = stored_config(client)
    created = current is None
    updated = not created and current != wanted
    if created or updated:
        if updated:
            drift = sorted(k for k in set(current) | set(wanted) if current.get(k) != wanted.get(k))
            print(f"automation {AUTOMATION_ID} differs in {drift}; rewriting it", file=sys.stderr)
        result = client.post(CONFIG_PATH, body)
        if result != {"result": "ok"}:
            raise TriggerFailed(f"POST {CONFIG_PATH} returned {result!r}")
        print(f"automation {AUTOMATION_ID} {'created' if created else 'updated'}", file=sys.stderr)
    else:
        print(f"automation {AUTOMATION_ID} already as wanted", file=sys.stderr)
    entity_id = wait_loaded(client, wanted)
    print(f"{entity_id} loaded; forwards who-is questions to {agent_id}", file=sys.stderr)
    return {
        "automation_id": AUTOMATION_ID,
        "entity_id": entity_id,
        "agent_id": agent_id,
        "created": created,
        "updated": updated,
    }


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
        # ha_add_anthropic's loader: a malformed line is named, never quoted.
        env = anthropic._load_env()
        url = args.url or require(env, "HA_URL")
        token = args.token or require(env, "HA_TOKEN")
        outcome = ensure_trigger(HaClient(url, token))
    except Exception as err:  # noqa: BLE001 - broad on purpose: no traceback may print the token
        # Only the type and message are printed, with any slice of the token replaced.
        print(f"ha_add_whois_trigger: {type(err).__name__}: {anthropic._redact(str(err), token)}", file=sys.stderr)
        return 1

    print(json.dumps(outcome))
    return 0


if __name__ == "__main__":
    sys.exit(main())
