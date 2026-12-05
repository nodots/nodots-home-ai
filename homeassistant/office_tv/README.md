# Office TV scripts (NUC)

A copy of the Home Assistant scripts that control the office TV (TCL 75QM5K,
192.168.77.200). They were made on the NUC through HA's script config API on
2026-12-05 and are kept here as source. Nothing in this repository installs
them.

| File | Goes to | Purpose |
|---|---|---|
| `scripts.yaml` | appended to `/config/scripts.yaml` | three scripts, below |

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

Install notes:

- `office_tv_on` needs `shell_command.guitar_remote` in `/config/configuration.yaml`
  and the key `/config/.ssh/guitar_pi`, which the Pi restricts to `~/bin/guitar-remote`.
- `office_tv_on` fails while the SMSL DO100 PRO's HDMI ARC cable is plugged into
  the TV: every CEC message from the Pi then times out.
- `office_tv_hdmi1` needs the Android Debug Bridge (`androidtv`) integration
  for 192.168.77.200:5555, which creates `media_player.android_tv_192_168_77_200`,
  and Network debugging on in the TV's Developer options.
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
