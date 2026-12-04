# Voice music automations (NUC)

A copy of the Home Assistant config that makes Assist play music through Music
Assistant (MA). It was built by hand on the NUC (`~/home-ai/homeassistant/`) on
2026-11-23 and is kept here as source. Nothing in this repository installs it.

| File | Goes to | Purpose |
|---|---|---|
| `automations.yaml` | appended to `/config/automations.yaml` | five automations, below |
| `ma_shuffle_local.py` | `/config/ma_shuffle_local.py` | prints 40 random library tracks that have a local file (no `.m4p`) as JSON |
| `shell_command.yaml` | `shell_command:` in `/config/configuration.yaml` | exposes the script as `shell_command.ma_shuffle_local`; run `shell_command.reload` |

Automations:

- `voice_artist_in_office`: "play [the] artist|music by|songs by X in [the] office" and "play X in [the] office".
- `voice_play_here`: "play [the album|artist|song|track] X" plays in the area of the device that heard it (bathroom, office, sala). Exact name match first, then the first artist, track or album.
- `voice_shuffle_local`: "play [some] music|songs|something|anything|tunes", "play my music", "shuffle [my] music|library|songs".
- `voice_skip_track`: "skip [this] [song|track|one]", "skip to [the] next ...", "next song|one".
- `duck_music_while_listening`: drops the player in the satellite's area to 15% while the Voice PE listens and speaks, then restores it (30 s limit).

Install notes:

- `config_entry_id` in `voice_artist_in_office` and `voice_play_here` is the
  `music_assistant` config entry id of this HA instance. Replace it with the id in
  `/config/.storage/core.config_entries` on another instance.
- The area map in the automations assumes the Voice PE's two devices are in the
  `office` area and `media_player.office`, `media_player.sala` and
  `media_player.home_assistant_voice_0ada98` exist.
- The Apple Music provider and its user token live in MA's own config on the NUC.
  The token is not in this repository.
- `voice_artist_in_office` and `voice_play_here` skip phrases naming audible, a
  book, a podcast, an episode (and the news, for `voice_play_here`), so the
  podcast and Audible automations on the NUC keep their phrases. They also skip
  generic words ("music", "songs", "something", "anything", "tunes").
