# Office Pi (`office-media`)

A copy of the configuration on the office Raspberry Pi 5 (`office-media`,
192.168.77.106, Debian 13 trixie, user `kenr`, labwc desktop with LightDM
autologin). It was set up by hand on 2026-12-05 and is kept here as source.
Nothing in this repository installs it.

The Pi's micro-HDMI port HDMI0 is cabled to the office TV (TCL Google TV,
192.168.77.200) on TV input **HDMI 1**. The TV's input HDMI 2 does not pass
CEC: every send from the Pi times out there.

| File | Goes to | Purpose |
|---|---|---|
| `guitar-remote` | `~/bin/guitar-remote` (mode 755) | forced command for Home Assistant's SSH key; `tv-on` wakes the TV over HDMI-CEC and switches it to HDMI 1; `gx <words>` runs `gx`; `guitarix-start` and `guitarix-stop` start and stop the engine and web UI services |
| `gx.py` | `~/bin/gx` (mode 755) | Guitarix voice commands over the engine's JSON-RPC socket: `preset [NAME]`, `next`, `previous`, `play`, `mute`, `bypass`, `tuner on/off`; HA automation `voice_guitarix` (in `~/home-ai/homeassistant/automations.yaml` on the NUC, not in this repo) calls it through `guitar-remote` |
| `cec-playback.service` | `~/.config/systemd/user/cec-playback.service` | registers the Pi as CEC playback device `office-media` on HDMI0 at boot |
| `ha-dashboard.desktop` | `~/.config/autostart/ha-dashboard.desktop` | opens Chromium in kiosk mode (fullscreen, no tabs, address bar or panel) on the HA dashboard at desktop login; Alt+F4 or `pkill -x chromium` closes it |
| `kanshi.config` | `~/.config/kanshi/config` | TV output `HDMI-A-1` at 3840x2160, scale 2 (desktop laid out at 1920x1080); kanshi applies it at login, `kill -HUP $(pgrep -x kanshi)` reloads it |
| `labwc-rc.xml` | `~/.config/labwc/rc.xml` | `/etc/xdg/labwc/rc.xml` with the window theme set to `PiXonyx` (dark) |
| `desktop-items.conf` | `~/.config/pcmanfm/default/desktop-items-0.conf` and `desktop-items-HDMI-A-1.conf` | `/etc/xdg/pcmanfm/default/desktop-items-0.conf` with the wallpaper set to `RPiSystem_dark.png` |

## Install

```sh
systemctl --user daemon-reload
systemctl --user enable --now cec-playback.service
```

`kenr` is in group `video` (needed for `/dev/cec0`) and lingers, so the user
unit runs at boot without a login and without sudo.

Dark mode for GTK apps, the panel and Chromium:

```sh
gsettings set org.gnome.desktop.interface gtk-theme PiXonyx
gsettings set org.gnome.desktop.interface color-scheme prefer-dark
labwc --reconfigure
pcmanfm --reconfigure
```

Run these from the desktop session, or over SSH with
`XDG_RUNTIME_DIR=/run/user/$(id -u) WAYLAND_DISPLAY=wayland-0` exported.

Caddy's root certificate, so Chromium trusts `https://192.168.77.103/` (see
[HTTPS access](../../README.md#https-access); copy `~/home-ai/caddy-root.crt`
from the NUC to `~/caddy-root.crt` first):

```sh
mkdir -p ~/.pki/nssdb && certutil -d sql:$HOME/.pki/nssdb -N --empty-password
certutil -d sql:$HOME/.pki/nssdb -A -t "C,," -n home-ai-caddy -i ~/caddy-root.crt
```

## Notes

- `--password-store=basic` stops Chromium asking to create a GNOME keyring on
  the TV, where there is no keyboard. Saved logins are stored unencrypted in the
  Chromium profile.
- The dashboard opens without a login because HA on the NUC has a
  `trusted_networks` auth provider for 192.168.77.0/24 with
  `allow_bypass_login`, listed before `homeassistant` (the login page uses the
  first provider). That HA config is not in this directory.
- HA calls `tv-on` through `shell_command.guitar_remote` (script
  `script.office_tv_on`), with the key `/config/.ssh/guitar_pi` that the Pi's
  `authorized_keys` restricts to `command="/home/kenr/bin/guitar-remote"`.
- CEC reaches the TV when it is on or in standby. When the TV has been
  unplugged, the Pi sees HDMI `disconnected` and CEC sends fail.
- The `start`, `stop`, `status`, `play` and `stopplay` actions call
  `guitar-rec` and `guitar-play` in `~/bin` on the Pi, which are not in this
  directory.
- `ha-dashboard.desktop` and the dark-mode settings were not tested across a
  reboot. `cec-playback.service` was.

## Real-time audio

`kenr` must be in the `pipewire` group (`sudo usermod -aG pipewire kenr`, then
reboot). `/etc/security/limits.d/` grants that group `rtprio 95`; without it
every PipeWire data loop runs as an ordinary process. On 2026-12-11 that made
the filter-chain process (`office_music`, `office_limiter`) drop samples under
Chromium load: a 1 kHz test tone through the limiter showed 17 waveform jumps
in 20 s (heard as clicks and dropouts), none sent to the SMSL directly. After
the group change and a reboot the data loops ran SCHED_FIFO (83, 88) and the
same test showed none, with the Guitarix UI open in Chromium.

## Safety limiter

The ADAMs run at 100 and the SMSL front panel at 99 (range 00–99; the DO100
PRO has no fixed-output mode), so a full-scale signal into the SMSL would play
at full power. Every office source plays into a limiter sink instead, set up
2026-12-08.

| File | Goes to | Purpose |
|---|---|---|
| `limiter/office-limiter.conf` | `~/.config/pipewire/filter-chain.conf.d/office-limiter.conf` | filter-chain sink `office_limiter` ("Office out (limited)"): x42 `dpl` true-peak limiter, ceiling −25 dBFS, unity gain below; its output targets the SMSL |
| `limiter/office-music.conf` | `~/.config/pipewire/filter-chain.conf.d/office-music.conf` | filter-chain sink `office_music` ("Office music (-20 dB)"), the default sink (`wpctl set-default` on its id): Sendspin and AirPlay play into it, it takes 20 dB off and feeds `office_limiter`. Music had peaked near −6 dBFS at the limiter and lost ~19 dB to limiting (2026-12-11); after it, music peaked at −27.6 dBFS and passed unlimited |
| `limiter/51-smsl-not-fallback.conf` | `~/.config/wireplumber/wireplumber.conf.d/51-smsl-not-fallback.conf` | gives the SMSL session priority 100, so streams fall back to the XVF3800 (jack unconnected) when `office_limiter` is absent |
| `limiter/restart-with-wireplumber.conf` | `~/.config/systemd/user/filter-chain.service.d/restart-with-wireplumber.conf` | `PartOf=wireplumber.service`: a WirePlumber restart or stop takes filter-chain with it |
| `limiter/uphold-filter-chain.conf` | `~/.config/systemd/user/wireplumber.service.d/uphold-filter-chain.conf` | `Upholds=filter-chain.service`: filter-chain is started whenever WirePlumber runs, and again if it stops |

```sh
# dpl without root: extract it from the Debian package into ~/.lv2
d=$(mktemp -d) && cd "$d" && apt-get download x42-plugins \
  && dpkg-deb -x x42-plugins_*.deb x && mkdir -p ~/.lv2 \
  && cp -r x/usr/lib/lv2/dpl.lv2 ~/.lv2/
systemctl --user daemon-reload
systemctl --user restart wireplumber filter-chain
wpctl set-default office_limiter        # by name or by its id from wpctl status
wpctl set-volume <SMSL id> 1.0
```

- Remove any `default.configured.audio.sink.N=alsa_output.usb-SMSL…` line from
  `~/.local/state/wireplumber/default-nodes`. WirePlumber falls back to a sink
  in that history before it looks at priority.
- Sendspin runs with `--hardware-volume false`: the MA volume scales only
  Sendspin's own stream. With hardware volume it set the default sink's
  volume, which is `office_limiter`; on 2026-12-08 that left the limiter at
  0.30 (−31 dB) for every source, Guitarix and AirPlay included.
  `office_input_agent.py` holds the `office_limiter` volume at 1.0. The SMSL
  sink stays at 1.0.
- The limiter's output stream has `node.dont-fallback` and `node.linger`, not
  `node.dont-reconnect`. When the SMSL leaves PipeWire (DAC on another input)
  the stream waits unlinked, and WirePlumber links it again when the SMSL
  returns. Tested 2026-12-08 with `wpctl set-profile <SMSL device> 0`, then
  `1`: no link while off, both channels relinked on return.
- Measured with the SMSL muted: 1 kHz tones at −35/−25/−10/0 dBFS into
  `office_limiter` reached the SMSL at −34.3/−24.8/−24.8/−24.7 dBFS.
  Road Hawg at MA 0.3 peaked at −3.4 dBFS before a −31.4 dB volume, about
  −35 dBFS at the DAC.
- With filter-chain stopped, Shairport moved to the XVF3800 and nothing fed the
  SMSL; it moved back when filter-chain started.
- A WirePlumber restart removes filter-chain's nodes while the filter-chain
  process keeps running. With the two drop-ins (systemd 257), tested with the
  SMSL muted: WirePlumber restart, stop then start, and `kill -s KILL` of
  filter-chain each ended with `office_limiter` present, the default sink, and
  the only feed into the SMSL.
- WirePlumber does not relink after the SMSL is unplugged and plugged into
  another USB port (2026-12-11: sink back, limiter output left unlinked, no
  sound). `office_input_agent.py` checks every 2 s and links
  `office_limiter.output` to the SMSL when the SMSL is present and unlinked;
  tested by unlinking by hand: relinked 1.5 s later.
- `guitarix-engine` links `gxweb_fx` to `office_limiter`, not to the SMSL.
- Measured 2026-12-08 after the change: a 440 Hz tone at −30 dBFS into
  `office_limiter` reached the SMSL at −29.1 dBFS (−60.8 dBFS before, at
  volume 0.30).
- The limiter caps peaks, not average level.

## Instrument input

Guitarix takes its input from a mixer, not from the JAM directly: the JAM (an
electric guitar) and Scarlett 2i2 inputs 1 and 2 (two condenser mics on an
acoustic) feed it, and an agent decides which one is heard.

| File | Goes to | Purpose |
|---|---|---|
| `input/office-instrument-in.conf` | `~/.config/pipewire/filter-chain.conf.d/` | filter-chain mixer `office_instrument_in` (a stream, not a sink): In 1 JAM, In 2/3 Scarlett, one mono output; starts with the JAM at unity and the mics off |
| `input/office_input_agent.py` | `~/.local/share/office-input/` | meters the three inputs and sets the mixer gains; holds `office_limiter` at volume 1.0 |
| `input/office-input-agent.service` | `~/.config/systemd/user/` | runs the agent |

`guitarix-engine` links the three inputs to the mixer and the mixer to
`gxweb_amp:in_0`.

The agent's rules:

- The JAM is heard whenever it is played (block peak above −50 dBFS), since
  the mics also hear the speakers playing it.
- The mics take over when they peak above −30 dBFS, the JAM has been idle for
  10 s, and no other stream (AirPlay, Sendspin) is running into
  `office_limiter`. They drop out as soon as one starts: the mics would feed
  the music back through Guitarix.
- With nothing played, the last choice stays.
- Gain moves toward a −12 dBFS peak at Guitarix's input, within −12..+12 dB:
  down at 10 dB/s, up at 1 dB/s, held through silence. The two mics share one
  gain at half each, so their sum peaks near the target.
- The speaker feed stays capped by `office_limiter` at −25 dBFS.

```sh
systemctl --user restart filter-chain guitarix-engine
systemctl --user enable --now office-input-agent
systemctl --user status office-input-agent    # selection changes are logged
```

Known gaps: the coach (`coach/`) still listens to the JAM only. Feedback
between the mics and the speakers is not detected; turn the SMSL down when
playing the acoustic near the speakers.

## Voice satellite

A reSpeaker XVF3800 (USB, 2 ch, 16 kHz) on the Pi is the office Assist
satellite: wake word `okay_nabu` on the Pi (microWakeWord), speech to HA on the
NUC, replies through `office_limiter`. HA Wyoming entry "Office satellite"
(192.168.77.106:10700), area Office, pipeline Claude.

| File | Goes to | Purpose |
|---|---|---|
| `voice-satellite/xvf-mic` | `~/.local/bin/xvf-mic` (mode 755) | records the XVF3800 in stereo and writes channel `XVF_CHANNEL` (default 0) as mono s16 |
| `voice-satellite/wyoming-satellite.service` | `~/.config/systemd/user/` | wyoming-satellite on :10700, mic channel 1, replies via `pw-play --raw` to the default sink at `--snd-volume-multiplier 0.25` (−12 dB, set by ear with the SMSL at 99 and ADAMs at 100); logs to the journal (`journalctl --user -u wyoming-satellite`) |
| `voice-satellite/wyoming-microwakeword.service` | `~/.config/systemd/user/` | wyoming-microwakeword on 127.0.0.1:10400; logs to the journal (`journalctl --user -u wyoming-microwakeword`) |
| `journald/90-persistent.conf` | `/etc/systemd/journald.conf.d/` (root, mode 644) | `Storage=persistent`, `SystemMaxUse=200M`; overrides Raspberry Pi OS's `40-rpi-volatile-storage.conf`, which kept the journal in RAM and lost it at every reboot |
| `voice-satellite/xvf-aec-reference.service` | `~/.config/systemd/user/` | `pw-loopback` from the SMSL monitor to the XVF3800's USB playback, the far-end reference for its echo cancellation |

```sh
python3 -m venv ~/.local/share/wyoming-microwakeword-venv
~/.local/share/wyoming-microwakeword-venv/bin/pip install "git+https://github.com/rhasspy/wyoming-microwakeword"
git clone --depth 1 --branch v1.4.1 https://github.com/rhasspy/wyoming-satellite ~/.local/share/wyoming-satellite-src
python3 -m venv ~/.local/share/wyoming-satellite-venv
~/.local/share/wyoming-satellite-venv/bin/pip install -e ~/.local/share/wyoming-satellite-src
sudo install -D -m 644 journald/90-persistent.conf /etc/systemd/journald.conf.d/90-persistent.conf
sudo systemctl restart systemd-journald
systemctl --user daemon-reload
systemctl --user enable --now wyoming-microwakeword xvf-aec-reference wyoming-satellite
```

- Two venvs: wyoming-satellite and wyoming-microwakeword pin conflicting
  `wyoming` versions.
- wyoming-satellite 1.0.0 (PyPI) does not answer HA's ping; HA dropped it 5 s
  after every connect. v1.4.1 does. `pip install git+…@v1.4.1` builds a package
  without `wyoming_satellite.utils`, so it is installed editable from a clone.
- `pw-play` needs `--raw` and `-` (stdin); given a file name with `--raw` it
  drains at once, and without `--raw` it rejects stdin as an unknown format.
- Channel 1 is the XVF3800 ASR output (mux category 7, source 3: auto-select
  beam after echo cancellation, without the post-processor's noise
  suppression). Channel 0 is the processed beam (category 8), whose
  post-processing suppressed the wake word.
- The Voice PE uses the same wake word; both answer when both hear it.
- openWakeWord was not used: `tflite-runtime` has no wheel for Python 3.13 on
  aarch64.

### XVF3800 settings

Firmware 2.0.6. Control from user kenr needs the udev rule; the tool is
Seeed's `python_control/xvf_host.py` from
https://github.com/respeaker/reSpeaker_XVF3800_USB_4MIC_ARRAY.

| File | Goes to | Purpose |
|---|---|---|
| `voice-satellite/99-respeaker-xvf3800.rules` | `/etc/udev/rules.d/` | USB 2886:001a mode 0660 group `audio`, so `xvf_host.py` runs without root |

```sh
sudo cp voice-satellite/99-respeaker-xvf3800.rules /etc/udev/rules.d/
sudo udevadm control --reload && sudo udevadm trigger   # or replug the array
mkdir -p ~/.local/share/xvf-control
curl -sSLo ~/.local/share/xvf-control/xvf_host.py \
  https://raw.githubusercontent.com/respeaker/reSpeaker_XVF3800_USB_4MIC_ARRAY/master/python_control/xvf_host.py
python3 -m venv ~/.local/share/xvf-control/venv
~/.local/share/xvf-control/venv/bin/pip install pyusb libusb-package numpy
X="$HOME/.local/share/xvf-control/venv/bin/python $HOME/.local/share/xvf-control/xvf_host.py"

# host side: reference path at 0 dB (XMOS user guide 2.5.3)
amixer -c Array sset 'PCM',1 100%
wpctl set-volume <XVF3800 sink id> 1.0
sudo alsactl store Array

# device side, then write to flash
$X AUDIO_MGR_OP_L --values 8 0
$X AUDIO_MGR_OP_R --values 7 3
$X AEC_ASROUTONOFF --values 1
$X AUDIO_MGR_REF_GAIN --values 20
$X SAVE_CONFIGURATION --values 1
```

| Setting | Value | Default | Why |
|---|---|---|---|
| ALSA `PCM`,1 | 0 dB | −20 dB | firmware sets `AEC_FAR_EXTGAIN` from it; at −20 dB the reference reached the AEC 24 dB low |
| XVF3800 sink volume | 1.0 | — | at 0.40 `PCM`,0 was −23 dB and `AEC_FAR_EXTGAIN` read −23 |
| `AUDIO_MGR_OP_L` | 8 0 | 8 0 | processed beam, channel 0 |
| `AUDIO_MGR_OP_R` | 7 3 | 0 0 | ASR output on channel 1, used by `xvf-mic` |
| `AEC_ASROUTONOFF` | 1 | 0 | category 7 carries ASR beams, not per-mic AEC residuals |
| `AUDIO_MGR_REF_GAIN` | 20 | 8 | white noise at −40 dBFS: mic peaks 750–1650 against a post-gain reference of 1575 at 8; XMOS wants mics ≥ 6 dB below the reference (user guide 4.2.2). At 20 the reference is 3940; the −25 dBFS limiter ceiling keeps it below clipping |
| `AUDIO_MGR_MIC_GAIN` | 90 | 90 | unchanged |
| `AUDIO_MGR_SYS_DELAY` | 12 | 12 | unchanged; echo arrives 5–9 samples after the reference (GCC-PHAT, all four mics), causal and under the 40-sample limit (user guide 4.2.4) |

Measured 2026-12-08, Radiohead at MA 0.3, SMSL panel 50:

- Before: the AEC filter had adapted to the 24 dB-low reference. Read back
  over `SPECIAL_CMD_AEC_FILTER_*`, its frequency response averaged +8 to
  +13 dB (XMOS limit: below 0 dB, user guide 4.2.5) and stayed frozen after
  the gains changed. With the reference on, channel 1 rose to −1 dBFS; with
  it off, −38 dBFS. Wake word failed under music.
- `REBOOT` cleared the filter. After 30 s of music: response peak −5 dB,
  mean −34 dB, first peak at sample 30; channel 1 fell from −39 to −47 dBFS
  over 25 s (−41 with the reference off).
- Wake word under music at panel 50: 2 of 3 detected, both transcribed. At
  panel 75–99 it fails; see below.
- A filter that diverges again shows as channel 1 louder with the reference on
  than off; `$X REBOOT --values 1` reloads the saved settings with a fresh
  filter (restart `xvf-aec-reference` and `wyoming-satellite` after it).

### Result: the satellite does not work under music

> **Hardware evaluation failure.** The reSpeaker XVF3800 was bought as the
> office voice mic without checking it against this signal chain. The
> mismatch was knowable before purchase: XMOS's public user guide states that
> the echo canceller is mono (left channel only) and that a reference routed
> to the speaker before the XVF3800 risks acausality, and echo cancellation
> across two USB devices on separate clocks is a known failure (PipeWire
> issue #2165). None of this was checked. The result was weeks of shipping, a
> non-returnable device that cannot do its intended job, and days of tuning
> that could not succeed.
>
> **Rule for future hardware:** before ordering, check the device against the
> actual chain (clock domains, mono vs stereo, where the reference comes
> from, sample rates, free ports, driver and firmware openness, known failure
> reports) and write down the risks, with sources, before the purchase.

At SMSL panel 75–99 (normal listening level) the wake word fails with music
playing. The settings above do not fix it; measured 2026-12-08:

- Echo at the mics is 9–11 dB above the post-gain reference at panel 99
  (white noise, mic gain 90). Mic gain 12 brought the AEC filter under 0 dB,
  but suppression on channel 1 stayed at 3.8–5.4 dB.
- Reference-to-mic coherence under music is 0.1–0.7 below 1 kHz and 0.02–0.08
  above 3 kHz; the most a linear canceller can remove is 1–5 dB.
- Two causes:
  - The XVF3800 cancels against the left channel only ("mono audio
    processing pipeline … uses the left channel as the AEC reference",
    XMOS user guide §2). The ADAMs play stereo, so content in the right
    speaker is not in the reference.
  - The SMSL and the XVF3800 run on separate USB clocks. The delay through
    `pw-loopback` changes on each start and drifts within a run (+2 to −17
    samples measured in 2 s windows); negative is acausal (user guide 4.2.4).
- A mono (L+R) reference with `AUDIO_MGR_SYS_DELAY` −48 gave filter peaks at
  samples 18–23 on all four mics and 6.4 dB suppression, against 3.8 dB for
  the stereo loopback. Not enough for the wake word; not applied.
- Rooting the XVF3800 does not help: the pipeline is mono by design and the
  firmware source is under the XCORE VocalFusion licence.

Echo cancellation needs the mics and the speaker output on one clock and a
reference covering both speakers. The planned fix uses the Scarlett 18i16: a
mic on its preamp, its coax S/PDIF out into the SMSL coax input (the SMSL then
runs on the Scarlett clock), and PipeWire echo-cancel (WebRTC AEC3) with a
stereo reference. The XVF3800 stays connected as the satellite for use with
music off; its flash holds `AUDIO_MGR_REF_GAIN` 20, mic gain 90,
`AUDIO_MGR_SYS_DELAY` 12.
