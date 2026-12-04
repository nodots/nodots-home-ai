"""Random local-library tracks for the "play music" voice command.

Run in the Home Assistant container (host network). Reads Music Assistant's token
from HA's music_assistant config entry. Prints one JSON object:
  {"found": true, "uris": [...]}  tracks that have a filesystem_local copy (DRM .m4p excluded)
  {"found": false, "error": ...}  nothing usable; no other source is substituted
"""
import json
import urllib.request

ENTRIES = "/config/.storage/core.config_entries"
MA_API = "http://127.0.0.1:8095/api"
COUNT = 40


def token():
    with open(ENTRIES) as f:
        entries = json.load(f)["data"]["entries"]
    return [e for e in entries if e["domain"] == "music_assistant"][0]["data"]["token"]


def main():
    req = urllib.request.Request(
        MA_API,
        data=json.dumps({"command": "music/tracks/library_items",
                         "args": {"order_by": "random", "limit": 400}}).encode(),
        headers={"Authorization": "Bearer " + token(), "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        tracks = json.load(resp)
    uris = []
    for t in tracks:
        for m in t["provider_mappings"]:
            if m["provider_instance"].startswith("filesystem_local") and m.get("available") \
                    and not m["item_id"].lower().endswith(".m4p"):
                uris.append(m["provider_instance"] + "://track/" + m["item_id"])
                break
        if len(uris) == COUNT:
            break
    if not uris:
        print(json.dumps({"found": False, "error": "no local tracks in the library"}))
        return
    print(json.dumps({"found": True, "uris": uris}))


main()
