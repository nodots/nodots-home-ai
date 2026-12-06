# Office TV scripts (NUC)

A copy of the Home Assistant scripts that control the office TV (TCL 75QM5K,
192.168.77.200). They were made on the NUC through HA's script config API on
2026-12-05 and are kept here as source. Nothing in this repository installs
them.

| File | Goes to | Purpose |
|---|---|---|
| `scripts.yaml` | appended to `/config/scripts.yaml` | five scripts, below |
| `automations.yaml` | appended to `/config/automations.yaml` | the voice automation `voice_office_movie_mode`, below |

Scripts:

- `office_tv_on` ("Office TV on"): wakes the TV over HDMI-CEC from the office
  Pi and switches it to HDMI 1. It calls `shell_command.guitar_remote` with
  `tv-on` (see [`pi/office-media`](../../pi/office-media/README.md)) and stops
  with an error when the command exits non-zero.
- `office_tv_hdmi1` ("Office TV to HDMI 1 (Pi)"): switches the TV to HDMI 1 over
  ADB by starting the passthrough input
  `com.tcl.tvinput/.TvPassThroughService/HW15`.
- `office_tv_youtube` ("Office TV YouTube"): opens the YouTube link in field
  `url` in the TV's YouTube app, by `remote.turn_on` on `remote.smart_tv_pro`
  with the link as `activity`. Tested 2026-12-05 with
  `https://www.youtube.com/watch?v=jNQXAC9IVRw`: the TV's media session reported
  the video playing.
- `office_tv_apple_tv_movie` ("Office TV Apple TV movie"): opens the movie in
  field `movie` (a `tv.apple.com` link or its `umc.cmc` id; ids get
  `https://tv.apple.com/mx/movie/`) in the Apple TV app over ADB. It
  force-stops the app first, because the app otherwise brings back a cached
  page. Then, every 5 s for up to 30 s, it reads the screen with
  `uiautomator dump`. It presses Play when a button reads ", Play" or
  ", Continue". It stops with an error when the page shows "How to Watch"
  (not owned on the TV's Apple ID) or never shows a Play button. Tested
  2026-12-05: Blade Runner (`umc.cmc.2f7fxf8y3u7yidd1b24vm65hv`, owned)
  played and the run finished; Apocalypse Now
  (`umc.cmc.34p6g8esi62ncametagl3s7ao`, not owned) ended aborted with
  `atv-not-owned`.
- `office_movie_mode` ("Office movie mode"): pauses `media_player.office` and
  `media_player.office_airplay` if playing, turns off `switch.office_lamp`,
  wakes the TV with `remote.turn_on` on `remote.smart_tv_pro`, waits up to 30 s
  for it, and opens the Apple TV app over ADB. It does not change the DAC
  input or the TV picture mode.

Automation:

- `voice_office_movie_mode` ("Voice: office movie mode"): Assist phrases
  "movie mode", "turn on / start / enable movie mode", "watch a movie / film
  [in the office]" and "movie time" run `script.office_movie_mode`, and Assist
  answers "Movie mode.". Tested 2026-12-05 with the text "movie mode" through
  `/api/conversation/process`: the office player went from playing to idle,
  the lamp stayed off (it was already off), and the TV showed the Apple TV app.

Install notes:

- `office_tv_on` needs `shell_command.guitar_remote` in `/config/configuration.yaml`
  and the key `/config/.ssh/guitar_pi`, which the Pi restricts to `~/bin/guitar-remote`.
- `office_tv_on` fails while the SMSL DO100 PRO's HDMI ARC cable is plugged into
  the TV: every CEC message from the Pi then times out.
- `office_tv_hdmi1` needs the Android Debug Bridge (`androidtv`) integration
  for 192.168.77.200:5555, which creates `media_player.android_tv_192_168_77_200`,
  and Network debugging on in the TV's Developer options.
- `office_tv_apple_tv_movie` and `office_movie_mode` use ADB through
  `androidtv.adb_command`, which times out reading output after 9 s, so each
  step is short. Every command ends with an `echo`: a command that prints
  nothing leaves the previous `adb_response` in place.
- The Apple TV app on the TV cannot buy or rent. Buy on a Mac or iPhone signed
  in to the same Apple ID (Mexico store); the movie then shows Play on the TV.
- The input ids come from `dumpsys tv_input` on the TV: `HW15`, `HW16` and `HW17`
  are `hdmi_port` 1, 2 and 3. The Android TV Remote key `TV_INPUT_HDMI_1` has no
  effect on this TV.
- `office_tv_youtube` needs the Android TV Remote integration, which creates
  `remote.smart_tv_pro`.
- Sound lagged the picture on 2026-12-05 because the TV was also streaming
  audio over Bluetooth A2DP to a paired laptop, which played it through its
  own speakers. Unpairing the laptop fixed it; ARC to the SMSL DO100 PRO is in
  sync. Check `dumpsys audio` (`Connected devices`) on the TV for a `bt_a2dp`
  device if sync drifts again.
