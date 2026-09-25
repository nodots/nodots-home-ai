#!/usr/bin/env python3
"""Register Wyoming Whisper and Piper in Home Assistant through the config-flow API.

For each of (WYOMING_HOST, WHISPER_PORT) and (WYOMING_HOST, PIPER_PORT): if a
``wyoming`` config entry already has that host and port, leave it; otherwise run
the ``wyoming`` user flow with ``{"host", "port"}``. Prints one JSON array on
stdout, one object per endpoint: ``host``, ``port``, ``entry_id``, ``title``,
``created``. Diagnostics go to stderr. The token is never printed.

Exit status is non-zero if a flow ends in anything other than ``create_entry``
or ``abort`` with reason ``already_configured``, or if existing state is
ambiguous (two entries for one endpoint).

Verified against home-assistant/core tag 2026.9.3:
- ``homeassistant/components/config/config_entries.py``: ``POST
  /api/config/config_entries/flow`` ``{"handler": "wyoming"}`` starts the flow;
  ``POST /api/config/config_entries/flow/<flow_id>`` submits a step;
  ``GET /api/config/config_entries/entry?domain=wyoming`` lists entries;
  ``DELETE /api/config/config_entries/flow/<flow_id>`` cancels a flow.
- ``homeassistant/components/wyoming/config_flow.py``: the ``user`` step takes
  ``host`` (str) and ``port`` (int). It never aborts ``already_configured``
  (only the hassio and zeroconf steps do), so duplicate prevention is done here.
- Entry listings carry no ``data`` (``ConfigEntry.as_json_fragment`` in
  ``homeassistant/config_entries.py``); host and port of existing entries are
  read from HA's persisted ``core.config_entries`` store under the data root.
  ``--url`` must therefore name the HA whose /config is
  ``${HOME_AI_DATA}/homeassistant``; against any other HA an existing entry is
  not found in the store and the script exits non-zero.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))

from helpers.env import data_root, load_env, require
from helpers.ha_client import HaClient, stored_entry_data

DOMAIN = "wyoming"
ENTRY_PATH = "/api/config/config_entries/entry"
FLOW_PATH = "/api/config/config_entries/flow"


class FlowFailed(RuntimeError):
    pass


def _existing(client: HaClient, root: Path) -> list[dict]:
    entries = client.get(f"{ENTRY_PATH}?domain={DOMAIN}")
    entries = [entry for entry in entries if entry["domain"] == DOMAIN]
    stored = stored_entry_data(root, [entry["entry_id"] for entry in entries])
    return [
        {
            "entry_id": entry["entry_id"],
            "title": entry["title"],
            "host": stored[entry["entry_id"]].get("host"),
            "port": stored[entry["entry_id"]].get("port"),
        }
        for entry in entries
    ]


def _matching(entries: list[dict], host: str, port: int) -> list[dict]:
    return [entry for entry in entries if entry["host"] == host and entry["port"] == port]


def _create(client: HaClient, root: Path, host: str, port: int) -> dict:
    form = client.post(FLOW_PATH, {"handler": DOMAIN})
    flow_id = form.get("flow_id")
    if form.get("type") != "form" or form.get("step_id") != "user" or not flow_id:
        raise FlowFailed(
            f"{host}:{port}: flow start returned type={form.get('type')!r} "
            f"step_id={form.get('step_id')!r} reason={form.get('reason')!r}"
        )

    try:
        result = client.post(f"{FLOW_PATH}/{flow_id}", {"host": host, "port": port})
    except RuntimeError:
        # A 400 schema error or a 5xx leaves the flow in progress; cancel it.
        client.delete(f"{FLOW_PATH}/{flow_id}")
        raise
    kind = result.get("type")
    if kind == "create_entry":
        entry = result["result"]
        return {"entry_id": entry["entry_id"], "title": entry["title"], "created": True}
    if kind == "abort" and result.get("reason") == "already_configured":
        found = _matching(_existing(client, root), host, port)
        if len(found) != 1:
            raise FlowFailed(
                f"{host}:{port}: flow aborted already_configured but {len(found)} matching entries exist"
            )
        return {"entry_id": found[0]["entry_id"], "title": found[0]["title"], "created": False}

    if kind == "form":
        # A re-shown form (e.g. errors={"base": "cannot_connect"}) leaves the flow
        # in progress; cancel it so no half-finished flow is left behind.
        client.delete(f"{FLOW_PATH}/{flow_id}")
    raise FlowFailed(
        f"{host}:{port}: flow ended type={kind!r} reason={result.get('reason')!r} "
        f"errors={result.get('errors')!r}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", help="Home Assistant base URL (overrides HA_URL)")
    parser.add_argument("--token", help="long-lived access token (overrides HA_TOKEN)")
    args = parser.parse_args(argv)

    results = []
    try:
        env = load_env()
        url = args.url or require(env, "HA_URL")
        token = args.token or require(env, "HA_TOKEN")
        client = HaClient(url, token)
        root = data_root()
        host = require(env, "WYOMING_HOST")
        endpoints = [(host, int(require(env, key))) for key in ("WHISPER_PORT", "PIPER_PORT")]

        for endpoint_host, port in endpoints:
            found = _matching(_existing(client, root), endpoint_host, port)
            if len(found) > 1:
                ids = [entry["entry_id"] for entry in found]
                raise FlowFailed(f"{endpoint_host}:{port}: {len(found)} wyoming entries already exist: {ids}")
            if found:
                outcome = {"entry_id": found[0]["entry_id"], "title": found[0]["title"], "created": False}
            else:
                outcome = _create(client, root, endpoint_host, port)
            action = "created" if outcome["created"] else "exists"
            print(f"{endpoint_host}:{port} {action} {outcome['entry_id']} ({outcome['title']})", file=sys.stderr)
            results.append({"host": endpoint_host, "port": port, **outcome})
    except RuntimeError as err:
        # FlowFailed, HaAuthError, HaHttpError, HaConnectionError, missing env keys.
        # Their messages never contain the token.
        print(f"ha_add_wyoming: {type(err).__name__}: {err}", file=sys.stderr)
        return 1

    print(json.dumps(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
