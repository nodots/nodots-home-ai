#!/usr/bin/env python3
"""Create the ``Local`` Assist pipeline (Wyoming STT -> HA agent -> Wyoming TTS) and prefer it.

Selects the STT and TTS engines from the entity registry: exactly one ``stt.*``
and exactly one ``tts.*`` whose registry ``platform`` is ``wyoming`` and which is not
disabled (``disabled_by`` is null). Any other
engine (for example ``tts.google_translate_en_com``, platform
``google_translate``) is never a candidate. Zero or several candidates in
either domain is an error, and no pipeline command is sent.

Idempotent on the name ``Local``: if one exists it is reused (and updated in
place if its fields differ from the wanted ones); if several exist the script
exits non-zero without changing anything. ``Local`` is then set as the
preferred pipeline. Prints the pipeline id on stdout; diagnostics go to stderr.
The token is never printed. No pipeline other than ``Local`` is touched.

Verified against home-assistant/core tag 2026.9.3
(commit 6de5eb18cd4502f94af44cfff3a02250d88716ed):
- ``homeassistant/components/assist_pipeline/pipeline.py:116-130``
  ``PIPELINE_FIELDS``: ``conversation_engine``, ``conversation_language``,
  ``language``, ``name`` (str) and ``stt_engine``, ``stt_language``,
  ``tts_engine``, ``tts_language``, ``tts_voice``, ``wake_word_entity``,
  ``wake_word_id`` (str or null) are all required on create and update.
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

PIPELINE_NAME = "Local"
PLATFORM = "wyoming"
CONVERSATION_ENGINE = "conversation.home_assistant"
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


def wanted_fields(stt_engine: str, tts_engine: str, voice: str) -> dict:
    return {
        "name": PIPELINE_NAME,
        "language": LANGUAGE,
        "conversation_engine": CONVERSATION_ENGINE,
        "conversation_language": LANGUAGE,
        "stt_engine": stt_engine,
        "stt_language": LANGUAGE,
        "tts_engine": tts_engine,
        "tts_language": TTS_LANGUAGE,
        "tts_voice": voice,
        "wake_word_entity": None,
        "wake_word_id": None,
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


def ensure_pipeline(client: HaClient, voice: str) -> str:
    stt_engine, tts_engine = select_engines(call(client, "config/entity_registry/list"))
    print(f"engines: stt={stt_engine} tts={tts_engine}", file=sys.stderr)

    voices = engine_voices(client, tts_engine)
    voice_ids = [item["voice_id"] for item in voices]
    if voice not in voice_ids:
        raise SelectionError(f"{tts_engine} has no voice {voice!r} for {TTS_LANGUAGE}; it offers {voice_ids}")

    wanted = wanted_fields(stt_engine, tts_engine, voice)
    listing = call(client, f"{PREFIX}/list")
    existing = [p for p in listing["pipelines"] if p["name"] == PIPELINE_NAME]
    if len(existing) > 1:
        raise SelectionError(f"{len(existing)} pipelines named {PIPELINE_NAME!r}: {[p['id'] for p in existing]}")

    if not existing:
        pipeline_id = call(client, f"{PREFIX}/create", **wanted)["id"]
        print(f"created {pipeline_id}", file=sys.stderr)
    else:
        pipeline_id = existing[0]["id"]
        drift = {k: (existing[0].get(k), v) for k, v in wanted.items() if existing[0].get(k) != v}
        if drift:
            # HA rebuilds the item from the update data alone
            # (assist_pipeline/pipeline.py:1956-1958), so carry over the one
            # optional field this script does not own.
            keep = {"prefer_local_intents": existing[0].get("prefer_local_intents", False)}
            call(client, f"{PREFIX}/update", pipeline_id=pipeline_id, **wanted, **keep)
            print(f"updated {pipeline_id}: {drift}", file=sys.stderr)
        else:
            print(f"exists {pipeline_id}", file=sys.stderr)

    if listing["preferred_pipeline"] != pipeline_id:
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
    args = parser.parse_args(argv)

    try:
        env = load_env()
        url = args.url or require(env, "HA_URL")
        token = args.token or require(env, "HA_TOKEN")
        voice = require(env, "PIPER_VOICE")
        pipeline_id = ensure_pipeline(HaClient(url, token), voice)
    except RuntimeError as err:
        # SelectionError, HaAuthError, HaCommandError, HaConnectionError, missing
        # env keys. Their messages never contain the token.
        print(f"ha_create_pipeline: {type(err).__name__}: {err}", file=sys.stderr)
        return 1

    print(pipeline_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
