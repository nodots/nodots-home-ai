#!/usr/bin/env python3
"""Create or update one Assist pipeline (Wyoming STT -> conversation agent -> Wyoming TTS).

Selects the STT and TTS engines from the entity registry: exactly one ``stt.*``
and exactly one ``tts.*`` whose registry ``platform`` is ``wyoming`` and which is not
disabled (``disabled_by`` is null). Any other
engine (for example ``tts.google_translate_en_com``, platform
``google_translate``) is never a candidate. Zero or several candidates in
either domain is an error, and no pipeline command is sent.

Flags:

- ``--name`` (default ``Local``): the pipeline this run owns. No other pipeline
  is created, updated or deleted.
- ``--agent home_assistant|anthropic`` (default ``home_assistant``):
  ``home_assistant`` is ``conversation.home_assistant``; ``anthropic`` is the
  single ``conversation.*`` entity whose registry ``platform`` is ``anthropic``
  (the rule ``scripts/ha_add_anthropic.py`` uses) and which is not disabled.
  Zero or several such entities is an error, and no pipeline command is sent.
- ``--prefer-local-intents`` / ``--no-prefer-local-intents``: set the field.
  Absent, an existing pipeline keeps its value and a new one gets false.
- ``--set-preferred``: make this pipeline the preferred one. Without it the
  preferred pipeline is never changed.

Idempotent on the name: if one pipeline has it, it is reused, and updated in
place only if a field (``prefer_local_intents`` included) differs from the
wanted one; if several have it the script exits non-zero without changing
anything. Prints the pipeline id on stdout; diagnostics go to stderr. The token
is never printed.

Standard invocations::

    ha_create_pipeline.py
    ha_create_pipeline.py --name Claude --agent anthropic --prefer-local-intents --set-preferred

Verified against home-assistant/core tag 2026.9.3
(commit 6de5eb18cd4502f94af44cfff3a02250d88716ed):
- ``homeassistant/components/assist_pipeline/pipeline.py:116-130``
  ``PIPELINE_FIELDS``: ``conversation_engine``, ``conversation_language``,
  ``language``, ``name`` (str) and ``stt_engine``, ``stt_language``,
  ``tts_engine``, ``tts_language``, ``tts_voice``, ``wake_word_entity``,
  ``wake_word_id`` (str or null) are all required on create and update;
  ``prefer_local_intents`` (bool, :128) is optional and defaults to false
  (:431, :455).
- ``assist_pipeline/pipeline.py:1956-1959``: an update rebuilds the pipeline
  from the update data alone, so every field this script sends is sent whole.
- ``assist_pipeline/pipeline.py:1232-1277``: with ``prefer_local_intents`` true
  and an agent other than ``conversation.home_assistant``, local intents are
  tried first and the agent is called only when none matches.
- ``assist_pipeline/pipeline.py:2212-2227`` registers the collection under
  ``assist_pipeline/pipeline`` with item id key ``pipeline_id``
  (``homeassistant/helpers/collection.py:573-575``); ``/create`` and
  ``/update`` take the fields flat (``collection.py:599-632``) and names are not
  unique, so de-duplication is done here.
- ``assist_pipeline/pipeline.py:2081-2093``: ``/list`` returns
  ``{"pipelines": [...], "preferred_pipeline": <id>}``;
  ``pipeline.py:2030-2042,2095-2108``: ``/set_preferred`` takes ``pipeline_id``.
- ``homeassistant/components/conversation/const.py:14``:
  ``HOME_ASSISTANT_AGENT = "conversation.home_assistant"``.
- ``homeassistant/components/wyoming/tts.py:97-128``: a voice id is the Wyoming
  voice name (``PIPER_VOICE``), grouped by the voice's own language; Piper
  reports ``en_US``, not ``en`` (``tts/engine/voices`` with ``en`` is null), so
  ``tts_language`` is ``en_US`` while the pipeline, agent and STT use ``en``.
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))

from helpers.env import load_env, require
from helpers.ha_client import HaClient, HaCommandError

DEFAULT_NAME = "Local"
PLATFORM = "wyoming"
HOME_ASSISTANT_AGENT = "conversation.home_assistant"
ANTHROPIC_PLATFORM = "anthropic"
AGENTS = ("home_assistant", "anthropic")
LANGUAGE = "en"
TTS_LANGUAGE = "en_US"
PREFIX = "assist_pipeline/pipeline"
ENGINE_WAIT_SECONDS = 30


class SelectionError(RuntimeError):
    pass


def select_engines(registry: list[dict]) -> tuple[str, str]:
    """Return ``(stt_entity_id, tts_entity_id)``: the single ``wyoming`` entity of each domain."""
    found: dict[str, list[str]] = {"stt": [], "tts": []}
    for item in registry:
        domain = item["entity_id"].split(".", 1)[0]
        # A disabled entity has no engine behind it; it is neither a candidate nor ambiguity.
        if domain in found and item.get("platform") == PLATFORM and item.get("disabled_by") is None:
            found[domain].append(item["entity_id"])
    problems = [
        f"expected exactly one {domain}.* entity with platform {PLATFORM!r}, found {len(ids)}: {sorted(ids)}"
        for domain, ids in found.items()
        if len(ids) != 1
    ]
    if problems:
        raise SelectionError("; ".join(problems))
    return found["stt"][0], found["tts"][0]


def select_agent(agent: str, registry: list[dict]) -> str:
    """Return the conversation engine for ``agent``.

    ``anthropic`` is the single enabled ``conversation.*`` entity whose registry
    ``platform`` is ``anthropic``; zero or several is a ``SelectionError``.
    """
    if agent == "home_assistant":
        return HOME_ASSISTANT_AGENT
    if agent != "anthropic":
        raise SelectionError(f"unknown agent {agent!r}; expected one of {list(AGENTS)}")
    ids = sorted(
        item["entity_id"]
        for item in registry
        if item.get("platform") == ANTHROPIC_PLATFORM
        and item["entity_id"].split(".", 1)[0] == "conversation"
        # A disabled entity has no agent behind it; it is neither a candidate nor ambiguity.
        and item.get("disabled_by") is None
    )
    if len(ids) != 1:
        raise SelectionError(
            f"expected exactly one conversation.* entity with platform {ANTHROPIC_PLATFORM!r}, found {len(ids)}: {ids}"
        )
    return ids[0]


def wanted_fields(
    name: str, conversation_engine: str, stt_engine: str, tts_engine: str, voice: str, prefer_local_intents: bool
) -> dict:
    return {
        "name": name,
        "language": LANGUAGE,
        "conversation_engine": conversation_engine,
        "conversation_language": LANGUAGE,
        "stt_engine": stt_engine,
        "stt_language": LANGUAGE,
        "tts_engine": tts_engine,
        "tts_language": TTS_LANGUAGE,
        "tts_voice": voice,
        "wake_word_entity": None,
        "wake_word_id": None,
        "prefer_local_intents": prefer_local_intents,
    }


def call(client: HaClient, type: str, **payload) -> object:
    return asyncio.run(client.ws_call(type, **payload))


def engine_voices(client: HaClient, tts_engine: str) -> list[dict]:
    """``tts/engine/voices`` for ``TTS_LANGUAGE``, waiting while the engine is not loaded yet.

    A freshly created Wyoming entry lists its entity in the registry before the
    TTS platform has loaded it; until then HA answers ``not_found``
    (``homeassistant/components/tts/__init__.py:1489-1495``). Any other error, or
    ``not_found`` past the deadline, is raised.
    """
    deadline = time.monotonic() + ENGINE_WAIT_SECONDS
    while True:
        try:
            result = call(client, "tts/engine/voices", engine_id=tts_engine, language=TTS_LANGUAGE)
        except HaCommandError as err:
            if "not_found" not in str(err) or time.monotonic() >= deadline:
                raise
            time.sleep(1)
            continue
        return result["voices"] or []


def ensure_pipeline(
    client: HaClient,
    voice: str,
    name: str = DEFAULT_NAME,
    agent: str = "home_assistant",
    prefer_local_intents: bool | None = None,
    set_preferred: bool = False,
) -> str:
    """Create or update the pipeline called ``name``; return its id.

    ``prefer_local_intents`` of ``None`` keeps an existing pipeline's value and
    gives a new one false. The preferred pipeline changes only with
    ``set_preferred``.
    """
    registry = call(client, "config/entity_registry/list")
    stt_engine, tts_engine = select_engines(registry)
    conversation_engine = select_agent(agent, registry)
    print(f"engines: stt={stt_engine} tts={tts_engine} conversation={conversation_engine}", file=sys.stderr)

    voices = engine_voices(client, tts_engine)
    voice_ids = [item["voice_id"] for item in voices]
    if voice not in voice_ids:
        raise SelectionError(f"{tts_engine} has no voice {voice!r} for {TTS_LANGUAGE}; it offers {voice_ids}")

    listing = call(client, f"{PREFIX}/list")
    existing = [p for p in listing["pipelines"] if p["name"] == name]
    if len(existing) > 1:
        raise SelectionError(f"{len(existing)} pipelines named {name!r}: {[p['id'] for p in existing]}")

    if not existing:
        wanted = wanted_fields(name, conversation_engine, stt_engine, tts_engine, voice, bool(prefer_local_intents))
        pipeline_id = call(client, f"{PREFIX}/create", **wanted)["id"]
        print(f"created {pipeline_id}", file=sys.stderr)
    else:
        current = existing[0]
        pipeline_id = current["id"]
        # assist_pipeline/pipeline.py:455: a stored pipeline without the field reads as false.
        have = {**current, "prefer_local_intents": current.get("prefer_local_intents", False)}
        keep_or_set = have["prefer_local_intents"] if prefer_local_intents is None else prefer_local_intents
        wanted = wanted_fields(name, conversation_engine, stt_engine, tts_engine, voice, keep_or_set)
        drift = {k: (have.get(k), v) for k, v in wanted.items() if have.get(k) != v}
        if drift:
            # HA rebuilds the item from the update data alone
            # (assist_pipeline/pipeline.py:1956-1959), so every field is sent.
            call(client, f"{PREFIX}/update", pipeline_id=pipeline_id, **wanted)
            print(f"updated {pipeline_id}: {drift}", file=sys.stderr)
        else:
            print(f"exists {pipeline_id}", file=sys.stderr)

    if set_preferred and listing["preferred_pipeline"] != pipeline_id:
        call(client, f"{PREFIX}/set_preferred", pipeline_id=pipeline_id)
        print(f"preferred {pipeline_id} (was {listing['preferred_pipeline']})", file=sys.stderr)
    return pipeline_id


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", help="Home Assistant base URL (overrides HA_URL)")
    parser.add_argument(
        "--token",
        help="long-lived access token (overrides HA_TOKEN; visible in the process list, so prefer the env file)",
    )
    parser.add_argument("--name", default=DEFAULT_NAME, help=f"pipeline name (default {DEFAULT_NAME!r})")
    parser.add_argument(
        "--agent",
        choices=AGENTS,
        default="home_assistant",
        help="conversation agent: home_assistant, or the single conversation entity of the anthropic platform",
    )
    parser.add_argument(
        "--prefer-local-intents",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="try local intents before the agent; absent keeps an existing pipeline's value (new: false)",
    )
    parser.add_argument(
        "--set-preferred",
        action="store_true",
        help="make this pipeline the preferred one (otherwise the preferred pipeline is left alone)",
    )
    args = parser.parse_args(argv)

    try:
        env = load_env()
        url = args.url or require(env, "HA_URL")
        token = args.token or require(env, "HA_TOKEN")
        voice = require(env, "PIPER_VOICE")
        pipeline_id = ensure_pipeline(
            HaClient(url, token),
            voice,
            name=args.name,
            agent=args.agent,
            prefer_local_intents=args.prefer_local_intents,
            set_preferred=args.set_preferred,
        )
    except RuntimeError as err:
        # SelectionError, HaAuthError, HaCommandError, HaConnectionError, missing
        # env keys. Their messages never contain the token.
        print(f"ha_create_pipeline: {type(err).__name__}: {err}", file=sys.stderr)
        return 1

    print(pipeline_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
