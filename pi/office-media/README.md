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
| `guitar-remote` | `~/bin/guitar-remote` (mode 755) | forced command for Home Assistant's SSH key; `tv-on` wakes the TV over HDMI-CEC and switches it to HDMI 1 |
| `cec-playback.service` | `~/.config/systemd/user/cec-playback.service` | registers the Pi as CEC playback device `office-media` on HDMI0 at boot |
| `ha-dashboard.desktop` | `~/.config/autostart/ha-dashboard.desktop` | opens Chromium in kiosk mode (fullscreen, no tabs, address bar or panel) on the HA dashboard at desktop login; Alt+F4 or `pkill -x chromium` closes it |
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

## Safety limiter

The ADAMs run at 100 and the SMSL front panel at 99 (range 00–99; the DO100
PRO has no fixed-output mode), so a full-scale signal into the SMSL would play
at full power. Every office source plays into a limiter sink instead, set up
2026-12-08.

| File | Goes to | Purpose |
|---|---|---|
| `limiter/office-limiter.conf` | `~/.config/pipewire/filter-chain.conf.d/office-limiter.conf` | filter-chain sink `office_limiter` ("Office out (limited)"): x42 `dpl` true-peak limiter, ceiling −25 dBFS, unity gain below; its output targets the SMSL |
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
- Sendspin (`--audio-device pipewire`) sets the default sink's volume from
  Music Assistant, so the MA volume is now the `office_limiter` volume, applied
  before the limiter. The SMSL sink stays at 1.0.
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
- `guitarix-engine` links `gxweb_fx` to `office_limiter`, not to the SMSL.
- The limiter caps peaks, not average level.

## Voice satellite

A reSpeaker XVF3800 (USB, 2 ch, 16 kHz) on the Pi is the office Assist
satellite: wake word `okay_nabu` on the Pi (microWakeWord), speech to HA on the
NUC, replies through `office_limiter`. HA Wyoming entry "Office satellite"
(192.168.77.106:10700), area Office, pipeline Claude.

| File | Goes to | Purpose |
|---|---|---|
| `voice-satellite/xvf-mic` | `~/.local/bin/xvf-mic` (mode 755) | records the XVF3800 in stereo and writes channel `XVF_CHANNEL` (default 0) as mono s16 |
| `voice-satellite/wyoming-satellite.service` | `~/.config/systemd/user/` | wyoming-satellite on :10700, mic channel 1, replies via `pw-play --raw` to the default sink at `--snd-volume-multiplier 0.25` (−12 dB, set by ear with the SMSL at 99 and ADAMs at 100); log `~/.local/state/wyoming/satellite.log` |
| `voice-satellite/wyoming-microwakeword.service` | `~/.config/systemd/user/` | wyoming-microwakeword on 127.0.0.1:10400; log `~/.local/state/wyoming/microwakeword.log` |
| `voice-satellite/xvf-aec-reference.service` | `~/.config/systemd/user/` | `pw-loopback` from the SMSL monitor to the XVF3800's USB playback, the far-end reference for its echo cancellation |

```sh
python3 -m venv ~/.local/share/wyoming-microwakeword-venv
~/.local/share/wyoming-microwakeword-venv/bin/pip install "git+https://github.com/rhasspy/wyoming-microwakeword"
git clone --depth 1 --branch v1.4.1 https://github.com/rhasspy/wyoming-satellite ~/.local/share/wyoming-satellite-src
python3 -m venv ~/.local/share/wyoming-satellite-venv
~/.local/share/wyoming-satellite-venv/bin/pip install -e ~/.local/share/wyoming-satellite-src
mkdir -p ~/.local/state/wyoming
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
- Channel 1: speech in a test peaked at 2000–4500 on channel 1 and 100–600 on
  channel 0. The firmware's channel layout is not documented by Seeed.
- The Voice PE uses the same wake word; both answer when both hear it.
- openWakeWord was not used: `tflite-runtime` has no wheel for Python 3.13 on
  aarch64.
