# HANDOFF: feat/office-audio-adapt (2026-12-08)

## Done (uncommitted; deployed to office-media)

- Sendspin `--hardware-volume false`: it was setting office_limiter volume (0.30 = -31 dB for all sources).
- Limiter output: `node.dont-fallback` + `node.linger`, no `dont-reconnect`. Relink tested with
  `wpctl set-profile 100 0` / `1` (SMSL device id 100).
- `pi/office-media/input/`: filter-chain mixer `office_instrument_in` (JAM, Scarlett 1/2 -> mono),
  `office_input_agent.py` (selection, AGC, holds limiter at 1.0), user unit `office-input-agent`.
- `guitarix-engine` links inputs through the mixer.
- Tests: tests/test_office_media_{input,limiter}.py, guitarix + pi tests updated. `make test`:
  10 failed, 293 passed, 47 errors; origin/main baseline: 10 failed, 257 passed, 47 errors (stack tests).
- Pi backups of replaced files: `~/backup-2026-12-08-input/`.
- Measured: -30 dBFS tone into office_limiter -> -29.1 dBFS at SMSL (was -60.8).

## Next

1. Owner listens: acoustic via mics, electric via JAM; AirPlay/Sendspin music level (now software volume).
2. Commit, PR, stamp (not done: owner has not asked to commit).
3. Not checked: MA shows Office after the Sendspin restart; coach still reads JAM only.

# HANDOFF: feat/office-media-guitarix

Source brief: `~/Downloads/guitarix-agent-handoff.md` (not in repo).

## Done

- PR #122 (LAN 192.168.77.0/24) merged as `8f530d3`.
- Branch `feat/office-media-guitarix` from `origin/main` @ `8f530d3`. No repo changes yet.
- Phase 1 step 1, baseline on `office-media` (read-only, 2026-11-28):
  - Debian 13 trixie, aarch64, kernel 6.18.50+rpt-rpi-2712, 4 cores, 4 GiB.
  - PipeWire/WirePlumber 1.4.2. Clock: rate 48000, allowed [48000], quantum 1024,
    min 32, max 2048, no force. `~/.config/pipewire` empty, no `~/.config/wireplumber`.
  - Node names:
    - SMSL sink (default): `alsa_output.usb-SMSL_SMSL_USB_AUDIO-00.analog-stereo`
    - Scarlett sink: `alsa_output.usb-Focusrite_Scarlett_2i2_USB-00.analog-stereo`
    - Scarlett source (default): `alsa_input.usb-Focusrite_Scarlett_2i2_USB-00.analog-stereo`
    - JAM source: `alsa_input.usb-Apogee_Electronics_JAM_96k-00.mono-fallback` (hw:4)
  - JAM: capture only, S32_LE container / 24 bits, mono, 44.1/48/88.2/96 kHz, USB full speed.
  - User services running: sendspin, shairport-sync, pipewire, pipewire-pulse,
    wireplumber, filter-chain (stock `/usr/share/pipewire/filter-chain.conf`).
  - Links: Shairport Sync FL/FR -> SMSL playback_FL/FR.
- Simulated install `--no-install-recommends guitarix pipewire-jack`: 11 new packages,
  0 removed, 0 upgraded, no jackd2. Candidates: guitarix 0.46.0+dfsg-1+b1,
  pipewire-jack 1.4.2-1+rpt5.

## Next

1. Owner runs the install (sudo needs a password):
   `! ssh -t office-media sudo apt-get install --no-install-recommends guitarix pipewire-jack`
2. Step 2, guitar capture test: owner plugs the guitar into the JAM. Record with
   `pw-record --target=alsa_input.usb-Apogee_Electronics_JAM_96k-00.mono-fallback`.
   Play back at low volume; ask the owner before any volume change.
3. Steps 3–6 of the plan: `pw-jack guitarix`, route by node name, quantum 128/256
   per client, presets. Re-check Sendspin, AirPlay, Downstairs group.

## Plan check

Package issue still matches: yes

## JSON-RPC probe (2026-11-28)

- Installed: guitarix 0.46.0, pipewire-jack. GUI running as transient user unit `guitarix-ui`.
- Probe: scratchpad `gx_rpc_probe.py`; engine `pw-jack guitarix -N -p 7000 -M -J -K -n gxprobe`
  inside `unshare -rn` (loopback only). Left `~/.config/guitarix/gxprobe_rc` on the Pi.
- Results: getversion `[1,1,"0.46.0"]`; banks/presets, parameterlist (3218 entries), get,
  set, setpreset, get_rack_unit_order, get_tuner_freq, getstate, jack_cpu_load all answered.
  `listen ["all"]` on a second connection received set notifications (143 after setpreset).
- Protocol facts: response `id` is a string; parse errors return `id: null`; `set` does not
  notify the sender; RPC binds `*:port`, no auth; engine needs ~6 s after start before replies.
- Not tested: level meters (`get_updates`?), Avahi advertisement (failed in netns).
- Meters (2026-11-28): `get_updates [ids]` returns peak-hold levels as a `set` notification
  to `listen ["param"]` connections, not to the caller (`jsonrpc.cpp:1224-1246`). Tested ids:
  `maxlevel.left`, `maxlevel.right`, `vu.v1`, `vu_st.v1`, `vu_st.v2` (all 0, no input linked).
  Passing a Bool id (e.g. `gx_outputlevel.on_off`) segfaults the engine: gateway must whitelist ids.
  Not verified: which meter is input vs output; nonzero values with signal.
- Meters with signal (2026-11-28): `maxlevel.left`/`.right` = stereo rack output peak
  (`gx_internal_ui_plugins.cpp:76-78`), read 0.007–1.84 per 0.5 s while playing; >1.0 means
  output above full scale. `vu.v1`, `vu_st.*` stayed 0 (plugins not in rack). No input meter seen.
  `-J` also skips the internal `gxprobe_amp:out_0 -> gxprobe_fx:in_0` link; without it the
  stereo rack gets silence. JAM raw capture hit 0.0 dBFS for 11 s: lower JAM input gain.
- Upstream ships a browser UI: `trunk/webui` (Enyo, "basic functionality"), served via
  websockify `--web=. '*':8000 localhost:7000`. Not in the Debian package. Evaluate before custom build.
- Tuner with signal (2026-11-28): `switch_tuner [1]` (int, not bool). `listen ["freq"]`
  pushes `tuner_changed [hz, semitones_from_A440]` ~10/s (191 in 20 s). Held A2 read
  110.2–110.6 Hz (+3 to +9 c); one outlier 63.4 Hz. Probe lib `drain()` needs a deadline,
  since tuner pushes never stop.
- Input level: no Guitarix input meter found; raw JAM capture peaks -7.7 to 0.0 dBFS (clipping).

## Upstream web UI + speakers (2026-11-28) — accepted by owner as "good enough for now"

- Web UI: `~/guitarix-webui-src` (sparse clone, guitarix `2a357f6`, bootplate/enyo submodules).
  Pip websockify rejects text frames (close 1003); the web UI sends text. Bundled
  `trunk/webui/websockify` works (no subprotocol -> raw text frames, `websocket.py:528-545`).
- Running (transient, not persistent):
  - Pi `gx-engine-test`: `unshare -rn` netns, `pw-jack -p 128 guitarix -N -p 7000 -J -K -n gxprobe`,
    links JAM -> gxprobe_amp:in_0, gxprobe_amp:out_0 -> gxprobe_fx:in_0, then
    `/tmp/unix_tcp_bridge.py /run/user/1000/gx-engine.sock 127.0.0.1 7000`.
  - Pi `gx-webui-test`: bundled websockify `--web=. --unix-target=<sock> 127.0.0.1:8000`.
  - Manual links gxprobe_fx:out_0/1 -> SMSL playback_FL/FR; `amp.out_master` = -20 dB.
  - Mac: `ssh -f -N -L 127.0.0.1:8000:127.0.0.1:8000 office-media`; UI at http://localhost:8000/debug.html.
  - Also still running: GUI instance `guitarix-ui` (gx_head) from earlier; not linked.
- Latency: quantum 1024 (21.3 ms) -> 128 (2.7 ms) via `pw-jack -p 128`; owner: acceptable.
  pw-top showed ERR 1 on JAM after restart; not re-checked over time.
- `systemctl --user stop gx-engine-test` hung (engine ignored SIGTERM); needed `kill -s KILL`.
- Open: JAM input clips (0.0 dBFS); persistence (units, routing by node name, reboot test);
  repo files under `pi/office-media/`; gateway with auth for LAN/iPad access.

## Persistent setup (2026-11-28, uncommitted on feat/office-media-guitarix)

- Repo: `pi/office-media/{guitarix-engine,guitarix-engine.service,guitarix-webui.service,
  unix_tcp_bridge.py,guitarix-webui-wss.patch,Caddyfile,caddy-guitarix.conf}`,
  `tests/test_office_media_guitarix.py` (21 passed with test_office_media_pi.py), README "Guitarix" section.
- Pi: user units guitarix-engine + guitarix-webui enabled and active (instance `gxweb`,
  state seeded from gxprobe_rc, master -20 dB). Test units, Mac tunnel, guitarix-ui stopped.
  Restart: 5.2 s, relinks by node name.
- Caddy 2.6.2 installed by owner: 401 without/with wrong creds (page and WS), :80 -> 308 https.
- Pending: owner exports Caddy root (sudo) for iPad/TV; browser test with password; reboot test;
  Sendspin/AirPlay check; commit + PR.
- Reboot 1: JAM link lost after boot. Fix: relink loop in guitarix-engine (tests with stub
  commands; 25 passed). Reboot 2: all 4 links up, JAM link re-made once by the loop,
  NRestarts=0, Caddy 401 without creds. pw-top ERR 17/9/15 from boot, unchanged over 30 s.
- `/` -> 302 `/debug.html` by design (no deploy.sh build). Root cert: ~/Downloads/office-media-caddy-root.crt.
- Pending: Sendspin/AirPlay playback check; commit + PR.
- Sendspin after Pi reboot: MA marked Office unavailable at 19:52:49 UTC and did not reconnect,
  though the Pi advertised `_sendspin._tcp` (seen from Mac) and MA could reach :8928. Owner chose
  `config/providers/reload` (sendspin) via MA API -> Office available, volume 72 (unchanged).
  Not fixed: next Pi reboot will need the same. Script: scratchpad ma_cmd.py (token on stdin).
- Playing library://track/13201 on Office: Sendspin stream (alsa_playback.python3.13, 44.1 kHz)
  mixes into SMSL with gxweb_fx and Shairport; ERR counts unchanged over 20 s.
- Sendspin reconnect cause (reproduced 20:16 UTC): `systemctl --user restart sendspin` -> MA Office
  unavailable, 0 connections for 60 s. Daemon sends goodbye `shutdown` on SIGTERM (client.py:911,
  aiosendspin 10.2.2 on Pi); MA's aiosendspin server keeps that URL in `_mdns_goodbye_urls`, does not
  redial, and ignores mDNS Updated for it until a Removed arrives (server.py:214-222, 1189-1192,
  1488-1499, 1560). Restored by provider reload. Fix not chosen (options: no-goodbye stop on Pi,
  e.g. KillSignal=SIGKILL; upstream issue).
- Fix A (branch fix/sendspin-no-goodbye, uncommitted): sendspin.service `KillSignal=SIGKILL`
  + test in test_office_media_pi.py (5 passed). Deployed to Pi; 2 restarts -> MA reconnected <5 s.
- Upstream: already fixed in aiosendspin 11.0.0 (Sendspin/aiosendspin#631, "after a shutdown
  goodbye the server reconnects like after restart"); MA support issue music-assistant/support#6888
  closed. MA 2.10.14 (2026-11-27) pins aiosendspin 11.0.0; NUC runs MA 2.10.9 (10.2.1).
  No new issue drafted (duplicate). Fix A can be reverted after MA >= 2.10.14.
- 2026-11-28 20:25 UTC: MA 2.10.14 deployed on NUC (branch chore/music-assistant-2.10.14, commit
  5ebf1d7, pushed; moved to NUC by git bundle since NUC cannot fetch GitHub). NUC checkout now on
  that branch: switch back to main after merge. aiosendspin 11.0.0 in container.
- Fix A reverted on Pi (KillSignal=15, repo unit unchanged). 2 restarts -> Office re-registered in
  ~3-4 s. Token auth ok; Office static delay 200 ms and Sala sync_adjust -20 kept.
- Memory added: check-upstream-first.

## Session 2026-11-28 evening: presets, EL84 crash, noise hunt

- Presets in `My Presets` on office-media: Setzer, AC15, Clean (current, master -22 dB).
  - AC15: 12ax7, preamp AC30, tonestack AC-15, cab AC-30, `poweramp` unit (mode Push Pull EL84, post), dide off.
  - Clean: AC15 with Pregain -6, Drive -6, gxdistortion.drive 0, poweramp.Pregain 0.
  - Setzer lost its unsaved tweaks (Treble 0.85, Middle 0.5, Bass 0.35, cab.treble +4, pre.treble +3, Drive 9, dide.level 70, master -19) in engine restarts.
- `insert_rack_unit` for `epiphone`/`orangedarkterror` segfaults Guitarix 0.46.0: upstream https://github.com/brummer10/guitarix/issues/304. Use `poweramp` + `poweramp.mode`. UI does not offer those units (`sys.visible_mono_plugins` lacks them).
- nodots-guitarix-ui PR #6 merged, deployed `9bd03fb`.
- Noise isolation (scripts on Pi: `/tmp/hum.sh <label> [s]`, `/tmp/hum.py`; recordings `~/recordings/hum/`):
  - JAM floor -107 dBFS (cable out, or guitar vol 0). Guitar at full adds ~30 dB; 60 Hz low, buzz 0.9-2.2 kHz.
  - Same noise on Gretsch 6120 (TV Jones) and Tele: source is shared environment, not guitar.
  - Touching strings: -10 dB. Lamp, Scarlett 2i2: no effect. Cable swap: within +/-6 dB capture variance.
  - 2 m from Pi: 1-4 kHz buzz -6 dB. Next: unplug SMSL ("smsl"), move/swap Pi PSU ("psu").
  - AC15 gain made noise 22 dB louder at speakers than Clean; `noiseshut` has no effect (no threshold).
  - Wet capture uses `pw-record -P stream.capture.sink=true --target=<SMSL sink>`; `--target=gxweb_fx` recorded silence.

## Session 2026-11-28 late: Act We Act preset, 256 frames, chord coach

- Presets: My Presets / Act We Act (MXR Distortion Plus pre 0.75, 12ax7, JCM800, 4x12, chorus 20%, noise_gate 0.017, master -8). JAM gain lowered: no input clipping at 256 frames.
- Merged: #126 (noise scripts), #127 (256 frames; 0 xruns in 87 s vs ~1/min at 128).
- Open PRs: nodots-home-ai#128 (coach service + Caddy /coach/*), nodots-guitarix-ui#7 (Coach panel).
  - Pi runs coach.service (enabled), UI deployed from PR commit 17f8855, Caddyfile with /coach installed.
  - After merging #7: `scripts/deploy_guitarix_ui.sh <sha>`; the script fails with a branch name (`checkout --detach <branch>` in a fresh clone).
- Coach data on Pi: ~/recordings/coach/act-we-act.{wav,chart.json} (recorded from SMSL feed, chart --switch-penalty 30).
- Open issue: coach had position null mid-track once (user suspects network work interrupting Sendspin). Offered alignment logging to /tmp/coach.log; not done.
- Music Assistant control from the Mac: scratchpad ma_cmd_lan.py (ws://192.168.77.103:8095/ws, token ~/.ma-token); Office queue id up2ab75431; Office volume 48. Autoplay continues after a track ends.
