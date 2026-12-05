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
