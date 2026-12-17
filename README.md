# Home AI Server

A local Home Assistant + Wyoming Whisper + Wyoming Piper + Ollama voice stack for development. This gives you a local speech-to-text → Home Assistant intent → text-to-speech pipeline, plus a local LLM server for later integration. Caddy serves Home Assistant over HTTPS to the other devices on the home network; see [HTTPS access](#https-access). With the `Claude` pipeline, requests Home Assistant cannot answer locally go to Claude through HA's built-in Anthropic integration; see [Claude](#claude) for what that sends out of the house and what it costs.

## Quick start

1. `make init`, which creates `~/home-ai` and `~/home-ai/.env` with the real path. Set `PROXY_HOSTS` in that file to this host's name and address; see [HTTPS access](#https-access).
2. `make venv`.
3. `make up`. The first run pulls images. Image downloads can stall on some networks; `make pull` can be re-run on its own, and completed layers are kept.
4. Onboard Home Assistant at http://localhost:8123 on this host. The root page redirects to `/onboarding.html` until onboarding is done. HTTPS through Caddy works only after steps 12 and 13.
5. Create a long-lived access token (Profile, Security, Long-lived access tokens). Put it in `~/home-ai/.env` as `HA_TOKEN=`. Never commit it.
6. Put your Anthropic API key in `~/home-ai/.env` as `ANTHROPIC_API_KEY=`, and make the file readable by you alone with `chmod 600 ~/home-ai/.env`. Never commit it.
7. Run `.venv/bin/python scripts/ha_add_wyoming.py`, which registers Whisper (:10300) and Piper (:10200) in HA.
8. Run `.venv/bin/python scripts/ha_add_anthropic.py`, which adds HA's Anthropic integration from the key and makes its conversation agent answer-only.
9. Run `.venv/bin/python scripts/ha_create_pipeline.py`, which creates the `Local` Assist pipeline and leaves the preferred pipeline alone.
10. Run `.venv/bin/python scripts/ha_create_pipeline.py --name Claude --agent anthropic --prefer-local-intents --set-preferred`, which creates the `Claude` pipeline and makes it the preferred one.
11. Run `.venv/bin/python scripts/ha_add_whois_trigger.py`, which sends "who is …" questions on the `Claude` pipeline to Claude; see [Who-is questions](#who-is-questions).
12. Run `.venv/bin/python scripts/ha_configure_http.py`, which makes HA trust Caddy as a proxy on this host. Its first run restarts HA.
13. `make ca`, which exports Caddy's root certificate to `~/home-ai/caddy-root.crt` and prints its fingerprint. Install it on each device as described in [HTTPS access](#https-access).
14. Run `scripts/ollama_pull.sh`, which pulls `OLLAMA_MODEL` (qwen3:8b, about 5 GB).
15. `make test`, then `make gate`.

All scripts are idempotent.

If you want no cloud at all, skip step 6 and step 8, run step 9 as `.venv/bin/python scripts/ha_create_pipeline.py --set-preferred` so that `Local` is preferred, and skip steps 10 and 11. `make test` and `make gate` still expect the key: they run `ha_add_anthropic.py` and the `Claude` invocation themselves, fail without the key, and leave `Claude` preferred when it is present. They also expect the who-is automation from step 11.

## Prerequisites

- Docker Engine (not Docker Desktop) with Compose v2, and your user in the `docker` group
- Python 3.12 with `venv`
- At least 25 GB free disk: about 15.7 GB of images and the 5.2 GB qwen3:8b model, plus headroom for Home Assistant data and the Whisper and Piper models.
- A browser for Home Assistant onboarding
- `openssl`, for `make ca`
- For HTTPS from other devices: ufw on the HA host
- An Anthropic API key and internet access, for Claude and for `make test`. Neither is needed for the offline `Local` pipeline.
- No GPU is required. The stack runs CPU-only.

## Layout

The repository lives at `~/Code/nodots-home-ai/`. The data root lives beside it at `~/home-ai/`, containing configuration and model data that persists across container restarts:

```text
~/home-ai/
├── .env
├── homeassistant/
├── whisper/
├── piper/
├── ollama/
├── caddy/
└── caddy-root.crt
```

The `.env` file is never committed and is created by `make init` with the real absolute path to `HOME_AI_DATA`.

`pi/office-media/` holds files installed on the office Raspberry Pi; see [Office media player](#office-media-player-raspberry-pi).

`caddy/` holds Caddy's local certificate authority, including its private key. The container creates `caddy/caddy` owned by root with mode 0700, so removing `~/home-ai` needs `sudo`. Losing `caddy/` means a new root certificate and installing it again on every device. `caddy-root.crt` is the public root certificate only, written by `make ca`.

## Scripts

### `ha_add_wyoming.py`

Registers Whisper (:10300) and Piper (:10200) in Home Assistant through the config-flow API. Idempotent: if a Wyoming config entry already has a given host and port, it is left unchanged.

Flags:
- `--url` (optional): Home Assistant base URL, overriding `HA_URL` from `.env`
- `--token` (optional): long-lived access token, overriding `HA_TOKEN` from `.env`

Note: This script reads host and port from HA's storage file under `HOME_AI_DATA`, because HA 2026.9.3's API does not expose them. The `--url` argument must point to the HA whose data is under `HOME_AI_DATA`.

### `ha_add_anthropic.py`

Adds Home Assistant's built-in Anthropic integration from `ANTHROPIC_API_KEY` in `.env`, then configures the integration's conversation agent:

- answer-only: it has no access to Home Assistant's controls, so it cannot operate devices;
- Claude Haiku 4.5, the integration's default model;
- web search on, so questions about current events are answered from the web rather than only from the model's training data (at most 5 searches per question; everything else at the integration's defaults);
- a prompt asking for one or two short sentences suited to speaking aloud, with no lists or markdown.

Web search is an advanced option, so the agent's "Recommended settings" is turned off; the other advanced options are written at the integration's defaults, which the agent already used. Idempotent: if an `anthropic` config entry already exists it is reused, and the conversation agent is rewritten only if it differs from the settings above. The key is read only from `.env` or the environment; there is no flag for it.

Flags:
- `--url` (optional): Home Assistant base URL, overriding `HA_URL` from `.env`
- `--token` (optional): long-lived access token, overriding `HA_TOKEN` from `.env`

Rotating the key is done by hand: enter the new key in HA's Anthropic integration settings, then update `ANTHROPIC_API_KEY` in `~/home-ai/.env`. The script never changes the key of an existing entry, because HA does not return it through the API.

### `ha_create_pipeline.py`

Creates or updates one Assist pipeline (Wyoming STT → conversation agent → Wyoming TTS). With no flags it creates the `Local` pipeline with HA's own agent. Idempotent on the name: if one pipeline has the name it is reused (and updated in place if its fields differ); if several have it the script exits with an error. No other pipeline is created, updated or deleted.

Flags:
- `--url` (optional): Home Assistant base URL, overriding `HA_URL` from `.env`
- `--token` (optional): long-lived access token, overriding `HA_TOKEN` from `.env`. It is visible in the process list, so prefer `.env`.
- `--name` (optional): the pipeline name, default `Local`
- `--agent home_assistant|anthropic` (optional): the conversation agent, default `home_assistant`. `anthropic` selects the single conversation agent of the Anthropic integration.
- `--prefer-local-intents` / `--no-prefer-local-intents` (optional): try HA's own intents before the agent, or not. Absent, an existing pipeline keeps its value and a new one has it off.
- `--set-preferred` (optional): make this pipeline the preferred one. Without it the preferred pipeline is left alone.

The two standard invocations are `ha_create_pipeline.py` (the `Local` pipeline) and `ha_create_pipeline.py --name Claude --agent anthropic --prefer-local-intents --set-preferred` (the `Claude` pipeline). Use these exactly; the script does not stop you from, for example, pointing `Local` at the Anthropic agent.

Note: This script selects only STT/TTS entities of the `wyoming` platform. It ignores others, such as `tts.google_translate_en_com`, which onboarding may add.

### `ha_add_whois_trigger.py`

Creates or updates one Home Assistant automation, "Who-is questions to Claude" (id `home_ai_whois_to_claude`), through HA's automation config API. Its conversation trigger matches "who is {question}" and "who's {question}", and branches on the agent of the pipeline that asked. On the Claude conversation agent it passes the whole sentence to that agent with `conversation.process` and returns the agent's answer as the reply. On any other agent, such as `Local`'s, it replies "I can only answer that on the Claude pipeline." and calls nothing. The agent is found as `ha_add_anthropic.py` finds it: the conversation agent of the single, loaded Anthropic entry. The script exits with an error, writing nothing, if there is no such agent. Prints one JSON object with `created` and `updated`.

Idempotent: if the stored automation already matches it changes nothing; if it differs in any way it is rewritten whole. HA writes `automations.yaml` itself; the script never edits that file.

Flags:
- `--url` (optional): Home Assistant base URL, overriding `HA_URL` from `.env`
- `--token` (optional): long-lived access token, overriding `HA_TOKEN` from `.env`. It is visible in the process list, so prefer `.env`.

### `ha_configure_http.py`

Makes Home Assistant trust Caddy, the reverse proxy on its own host: sets `use_x_forwarded_for` and `trusted_proxies` `["127.0.0.1/32", "::1/128"]`. Without them HA answers 400 to every request Caddy forwards. HA 2026.9.3 keeps its HTTP settings in its own store and ignores `http:` YAML after a one-time import, so the script uses HA's WebSocket API: it stores the change as a pending config (which restarts HA), checks a forwarded request under it, then promotes it to stable. On any failure after the change is stored it rolls back to the stable config and exits non-zero. Prints one JSON object with `updated` and `restarted`.

Idempotent: if the stable config already has both settings it prints `updated: false` and does not restart HA. Any other non-empty `trusted_proxies` is refused, not merged.

Flags:
- `--url` (optional): Home Assistant base URL, overriding `HA_URL` from `.env`
- `--token` (optional): long-lived access token, overriding `HA_TOKEN` from `.env`. It is visible in the process list, so prefer `.env`.

### `ollama_pull.sh`

Pulls `OLLAMA_MODEL` into the running `ollama` container, only if it is absent. Idempotent: reads from the environment when set and non-empty, otherwise from `${HOME_AI_DATA:-$HOME/home-ai}/.env`. Prints `already present: <model>` or `pulled: <model>` to stdout.

## Claude

The `Claude` pipeline is the preferred one, so it is what HA uses unless you pick another. It tries HA's own intents first, such as the time or a device command, and passes only a request that none of them matches to Claude. A device command that matches no device, such as "turn on the kitchen light" when there is no kitchen light, also reaches Claude, which can answer but cannot act. The `Local` pipeline remains fully offline, and can be selected in the Assist dialog.

### Who-is questions

HA's own intents treat any "who is …" question as a question about who is in a zone, so without help the `Claude` pipeline answers "who is the president of Mexico" locally with "Not any". The automation from `ha_add_whois_trigger.py` catches every question that starts "who is" or "who's" before HA's intents do. On the `Claude` pipeline it passes the question to Claude. The agent stays answer-only and the pipeline still tries HA's own intents first for everything else.

The automation's trigger also fires on the `Local` pipeline, because HA's own agent checks sentence triggers too. There it replies "I can only answer that on the Claude pipeline." and sends nothing out of the house, so `Local` stays offline for "who is …" questions.

The trade-offs:

- On `Claude`, presence questions such as "who is home" also go to Claude, which cannot see who is home. HA has no presence to report today (its one person's state is `unknown`), so it could not answer them either.
- On `Local`, "who is …" questions, presence ones included, get the fixed reply instead of HA's own answer.

### What leaves the house

Speech is transcribed by Whisper and spoken by Piper on this host; only text is sent. With the `Claude` pipeline:

1. The text of any request HA cannot answer locally is sent to Anthropic, and so is every question that starts "who is" or "who's".
2. Earlier turns from the same conversation session (about 5 minutes) go with it, including ones HA answered locally, plus a system prompt that includes the current date and time.
3. HA stores the API key in plain text in its own storage under `~/home-ai/homeassistant/.storage`.

### Cost

Each spoken or typed question that Claude answers costs a fraction of a cent in tokens. A question that Claude answers with web search also costs $10 per 1,000 searches, plus the search results as input tokens; Claude decides when to search, typically for current events. `make test` needs internet access and calls Claude Haiku 4.5 a few times, one of them with a web search, a few cents per run.

## HTTPS access

Caddy listens on TCP 443 and forwards to Home Assistant on 127.0.0.1:8123. Any device on the home network reaches HA at:

- `https://ha.home.arpa`
- `https://ha.local`
- `https://192.168.77.103`

Because the browser sees HTTPS with a trusted certificate, the Assist microphone works. The SSH tunnel (`ssh -N -L 18123:localhost:8123 nuc`) is no longer needed. Port 8123 stays closed to the LAN; HA is reached from other devices only through Caddy.

Caddy serves HTTP/1.1 and HTTP/2 on 443, with no HTTP/3. On port 80 it answers only with a permanent redirect (308) to the same URL over HTTPS, so typing `ha.local` or `http://ha.local` in a browser lands on `https://ha.local`. Its admin API is off. Access from outside the home is out of scope.

### `PROXY_HOSTS`

`PROXY_HOSTS` in `~/home-ai/.env` lists the names and addresses Caddy serves, comma-separated and set per host. On the NUC it is `ha.home.arpa, ha.local, 192.168.77.103`. Each entry gets a certificate from Caddy's local CA; an IP address gets an IP SAN. An address that is not listed gets no certificate, so its TLS handshake fails: an IPv6-literal URL, for example, does not work.

### Configuration changes

`make up` does not recreate `caddy` when only the Caddyfile changes, because the Caddyfile is inline in `compose.yaml` (measured on Compose 5.5.0). After editing it, or after changing `PROXY_HOSTS`, recreate the container:

```bash
docker compose --env-file ~/home-ai/.env up -d --force-recreate caddy
```

With the admin API off there is no reload.

### The `ha.home.arpa` name

The UniFi router (UDR7) answers DNS for `home.arpa`, the RFC 8375 name for home networks: `ha.home.arpa` is an A record for 192.168.77.103 (Settings, Policy Table, DNS; API `/proxy/network/v2/api/site/default/static-dns`). DHCP hands out the router as the DNS server and `home.arpa` as the domain. Check it with `dig +short @192.168.77.1 ha.home.arpa`.

### The `ha.local` name

The `mdns-alias` service publishes `MDNS_ALIAS` (`ha.local`) over mDNS as an A record for `MDNS_ALIAS_ADDRESS` (192.168.77.103, a DHCP reservation on the UniFi router). It runs python-zeroconf on the host network beside Home Assistant's own mDNS responder; both share UDP 5353. It binds to `MDNS_ALIAS_ADDRESS`, so it exits if that address is not on the host; update the key, and `PROXY_HOSTS`, if the reservation changes. Both values must appear in `PROXY_HOSTS`, or Caddy has no certificate for them.

Avahi on the host was tried and dropped (it is not installed now): a line in `/etc/avahi/hosts` makes avahi also publish a reverse record for the address, and that was rejected with "Local name collision" because the host's own name (`nuc10.local`) already has one. Until this service, a second LAN host (the NUC8) ran `avahi-publish -a -R ha.local 192.168.10.103` instead (the LAN was 192.168.10.0/24 then).

Check it from another LAN host with `dns-sd -G v4 ha.local` (macOS) or `avahi-resolve -4 -n ha.local` (Linux). If the service is down, `ha.local` does not resolve; `https://192.168.77.103` still works.

### Firewall

ufw admits 443, and 80 for the redirect, from the LAN only:

```bash
sudo ufw allow from 192.168.77.0/24 to any port 443 proto tcp
sudo ufw allow from 192.168.77.0/24 to any port 80 proto tcp
sudo ufw allow from 2806:104e:c:1836::/64 to any port 443 proto tcp
```

The IPv6 prefix is assigned by the ISP and can change; the IPv6 rule then needs replacing. Check `sudo ufw status numbered` for rules that allow 80 or 443 from anywhere, and delete them with `sudo ufw delete <number>`: they make the LAN-only rules meaningless. For browsers and phones, TCP 443 is what carries Home Assistant; TCP 80 only redirects to it.

A Home Assistant Voice PE needs one more rule. Home Assistant sends the satellite its spoken replies as a URL on its auto-detected internal address, `http://192.168.77.103:8123`, and the satellite downloads the audio from there. With 8123 closed to the LAN, every pipeline run still reports `tts-end`, but the device plays nothing; its serial log shows `Failed to connect to URL: http://192.168.77.103:8123/api/esphome/ffmpeg_proxy/...`. Reserve the satellite's address on the router (192.168.77.104 here) and open 8123 to that address only:

```bash
sudo ufw allow from 192.168.77.104 to any port 8123 proto tcp
```

The rule follows the satellite's IP; if its reservation changes, replace the rule.

Whisper (10300), Piper (10200) and Ollama (11434) publish their ports on 127.0.0.1 only, so they are not reachable from the LAN over IPv4 or IPv6. Docker-published ports bypass ufw, so this is what closes them, not the firewall.

### Installing the root certificate

`make ca` copies Caddy's root certificate to `~/home-ai/caddy-root.crt` and prints its SHA-256 fingerprint. The root is "Caddy Local Authority - 2026 ECC Root", valid to 2036. Each host has its own root and fingerprint. Copy `caddy-root.crt` to each device, install it as below, and compare the fingerprint the device shows with the one `make ca` printed.

**Chrome on Linux (deb package).** Chrome reads the NSS database in `~/.pki/nssdb`. If it does not exist yet, create it:

```bash
mkdir -p ~/.pki/nssdb && certutil -d sql:$HOME/.pki/nssdb -N --empty-password
```

Then import the root and check it; the second command prints its SHA-256 fingerprint:

```bash
certutil -d sql:$HOME/.pki/nssdb -A -t "C,," -n home-ai-caddy -i caddy-root.crt
certutil -d sql:$HOME/.pki/nssdb -L -n home-ai-caddy
```

Quit Chrome fully and reopen it.

**Firefox (snap).** Settings, Privacy & Security, Certificates, View Certificates, Authorities, Import. Choose `caddy-root.crt` and trust it for websites.

**iPhone (Safari and Chrome alike).** Chrome on iOS uses the system trust store, so one install covers both.

1. Get `caddy-root.crt` onto the phone by Mail or Files. Downloading it in Chrome does not offer the profile install.
2. Settings, General, VPN & Device Management: install the profile. Compare the SHA-256 fingerprint under More Details.
3. Settings, General, About, Certificate Trust Settings: enable full trust for the root.
4. For Chrome, allow the microphone: Settings, Apps, Chrome, Microphone.

**Android.** Settings, Security, Encryption & credentials, Install a certificate, CA certificate. Use `https://192.168.77.103`; `.local` names are unreliable on Android.

### Proxy trust in Home Assistant

HA answers 400 to a request carrying `X-Forwarded-For` from a peer it does not trust, and Caddy sends that header. `ha_configure_http.py` stores the trust for 127.0.0.1 and ::1 in HA's own HTTP config; see [Scripts](#ha_configure_httppy). A LAN peer is still not trusted.

## Office media player (Raspberry Pi)

A Raspberry Pi 5, hostname `office-media`, is the Music Assistant player for the office. It replaced the iPad's browser player on 2026-11-23. It plays over USB to the SMSL DO100 PRO DAC, which feeds the Adam A5X monitors. A reSpeaker XVF3800 will join it later as the office voice satellite; its echo cancellation needs the music to pass through PipeWire on the Pi, so the player outputs to PipeWire, not to an ALSA `hw:` device.

### Host

- Raspberry Pi OS (Debian 13 trixie, 64-bit, desktop), written with Raspberry Pi Imager. User `kenr`, SSH on.
- Wi-Fi `nodots-unifi`. It cannot join `nodots-6g`: that WLAN is WPA3-only, and Imager writes a WPA2 (`wpa-psk`) profile.
- UniFi DHCP reservation 192.168.77.106 for the Wi-Fi interface (MAC `88:a2:9e:dd:87:60`), beside the NUC (.103) and the bathroom Voice PE (.104). The router's DHCP pool is .200–.254.

### Player

The player is the [`sendspin`](https://github.com/Sendspin-Protocol/sendspin) CLI's daemon, version 9.1.0, run as a systemd user service. [`pi/office-media/sendspin.service`](pi/office-media/sendspin.service) is the installed unit. To set it up on a fresh Pi:

```bash
sudo apt-get install -y libportaudio2 pipewire-alsa   # PortAudio for sendspin; ALSA "pipewire" device
sudo loginctl enable-linger kenr                      # user services run without a login
python3 -m venv ~/.local/share/sendspin-venv
~/.local/share/sendspin-venv/bin/pip install sendspin==9.1.0
mkdir -p ~/.config/systemd/user
cp sendspin.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now sendspin.service
```

Without `pipewire-alsa`, the daemon exits with `Audio device 'pipewire' not found.` Without `libportaudio2`, `sendspin` exits with `PortAudio library not found.`

The daemon advertises itself over mDNS, and Music Assistant (Sendspin provider) connects to it and creates the player "Office". Music Assistant's volume drives the PipeWire sink volume (`--hardware-volume` is on by default for the daemon).

### Music Assistant and Home Assistant

- The Home Assistant entity is `media_player.office`, in the Office area. The area is what lets the built-in "pause music in the office" match.
- The sync group **Downstairs** (`media_player.downstairs`) holds Office, Sala and the bathroom Voice PE.
- Sync offsets, measured with a 1 s click track recorded on a MacBook microphone placed between two rooms, one room muted at a time:

  | Player | Setting | Value | Without it |
  |---|---|---|---|
  | Office | Sendspin static playback delay | 200 ms | Office ~200 ms behind the bathroom |
  | Sala | `sync_adjust` | −20 ms | Sala ~35–40 ms behind Office |

  A larger Sendspin static delay makes Office play earlier, not later. A negative `sync_adjust` makes Sala play earlier.
- Record such measurements with `sox -t coreaudio "MacBook Pro Microphone"`. `ffmpeg -f avfoundation` dropped about 11% of the samples, which reads as clock drift.

Two voice automations live in Home Assistant's `automations.yaml`, not in this repository:

- `voice_stop_music`: "stop [the] music in the {room}", "stop [the] music downstairs", "stop downstairs".
- `voice_move_playback`: "move it to the {room}", "move it downstairs".

Rooms are bathroom, office, sala (or living room) and downstairs. The `Claude` pipeline's agent has no device control, so these commands work only because `prefer_local_intents` lets Home Assistant match them first.

### Guitarix (guitar amp)

An electric guitar plugs into an Apogee JAM 96k on the Pi. Guitarix 0.46.0 (Debian package) processes it and plays through the SMSL DAC, beside Sendspin and AirPlay. Its web UI is at `https://office-media.local`, for devices on the home network.

```
JAM 96k ─► gxweb_amp ─► gxweb_fx ─► SMSL ─► A5X
                 ▲ JSON-RPC :7000 (private network namespace)
   unix socket ─┘ ◄─ websockify 127.0.0.1:8000 ◄─ Caddy :443 (login) ◄─ browser
```

- **Engine.** [`guitarix-engine`](pi/office-media/guitarix-engine), run by [`guitarix-engine.service`](pi/office-media/guitarix-engine.service) (user unit), starts `pw-jack -p 256 guitarix -N -p 7000 -J -a -n gxweb`. The 256-frame period is 5.3 ms at 48 kHz; the default 1024 frames (21.3 ms) gave an audible delay. On 2026-11-28, 128 frames (2.7 ms) gave about one xrun a minute on the JAM and the engine while playing; 256 gave none in 87 s. `-a` saves changes made from the web UI to `~/.config/guitarix/gxweb_rc`.
- **No LAN exposure of RPC.** Guitarix's JSON-RPC server listens on every interface and has no authentication. The script runs the engine under `unshare -rn`, which leaves it only a loopback interface; PipeWire is reached over its Unix socket, so audio is unaffected. [`unix_tcp_bridge.py`](pi/office-media/unix_tcp_bridge.py), in the same namespace, exposes the RPC port as `$XDG_RUNTIME_DIR/guitarix-engine.sock` (mode 600).
- **Wiring.** The script links JAM → `gxweb_amp:in_0` → `gxweb_amp:out_0` → `gxweb_fx:in_0` → SMSL `playback_FL`/`playback_FR` by node name. It exits if the engine's own ports do not appear within 30 s, and then every 2 s re-makes any of the four links that is missing: on 2026-11-28 the JAM link made during boot was gone a minute later, and an unplugged device drops its links too. If the engine or the bridge exits, the script exits 1 and the unit restarts. `-J` stops Guitarix from linking anything itself, including the amp-to-effects link, which the script makes.
- **Stopping.** Guitarix ignores SIGTERM in this mode, so the unit has `TimeoutStopSec=5`, after which systemd kills it. Changes are already saved by `-a`.
- **Web UIs.** [`guitarix-webui.service`](pi/office-media/guitarix-webui.service) runs upstream's bundled websockify on 127.0.0.1:8000 and serves `~/guitarix-web`:
  - `/`: [nodots-guitarix-ui](https://github.com/nodots/nodots-guitarix-ui) (React + MUI), built on a Mac and installed by [`scripts/deploy_guitarix_ui.sh <git ref>`](scripts/deploy_guitarix_ui.sh), since the Pi has no Node. `~/guitarix-web/VERSION` holds the deployed commit.
  - `/legacy`: upstream's `trunk/webui` (Enyo), a symlink to `~/guitarix-webui-src/trunk/webui`; Caddy sends `/legacy` to its `debug.html`. [`guitarix-webui-wss.patch`](pi/office-media/guitarix-webui-wss.patch) makes it use `wss://` on port 443 when the page is HTTPS.

  Both UIs reach the engine at `/json`. The pip `websockify` does not work: it closes on the text frames the UIs send (`1003 Unsupported: Text frames are not supported`). websockify serves the files rather than Caddy because `/home/kenr` is mode 700 and Caddy runs as `caddy`.
- **HTTPS, LAN only.** Caddy 2.6 (Debian package) serves [`Caddyfile`](pi/office-media/Caddyfile) with `tls internal`. It drops connections from addresses outside `private_ranges` and `fe80::/10`. There is no login: with Basic auth, Safari on the iPad asked for the password again on every refresh. HTTP on port 80 redirects to HTTPS. Caddy's root certificate is a different one from the NUC's: install it on each device as in [Installing the root certificate](#installing-the-root-certificate).
- **Noise measurements.** [`noise/noise-record LABEL [SECONDS]`](pi/office-media/noise/noise-record) records the JAM input and the SMSL's monitor together to `~/recordings/noise/LABEL-{dry,wet}.wav` and prints [`noise_analyze.py`](pi/office-media/noise/noise_analyze.py)'s levels in dBFS: rms, hum (60 Hz and harmonics), buzz (1–10 kHz between the harmonics) and six bands. `noise_analyze.py --timeline FILE` gives each second. On the Pi the two files live in `~/.local/share/noise/`; numpy comes from `python3-numpy`. On 2026-11-28 the JAM alone read -107 dBFS, and a guitar at full volume with muted strings -71 to -77 dBFS, mostly buzz at 0.9–2.2 kHz; captures of the same setup differed by up to 6 dB.
- **Play-along coach.** [`coach/`](pi/office-media/coach) compares the chord being played with the song's chord while a track plays, shown in the UI's Coach panel. Files on the Pi: the scripts in `~/.local/share/coach/`, [`coach.service`](pi/office-media/coach/coach.service) (user unit), and per song `~/recordings/coach/SONG.wav` plus `SONG.chart.json`.
  - **A song's chart.** Mute the guitar (`engine.mute`), play the track, record the SMSL feed with `pw-record -P stream.capture.sink=true --target=<SMSL sink> --format=s32` to `SONG.wav`, then `chord_chart.py SONG.wav SONG.chart.json --switch-penalty 30`. A band mix scores lower than a guitar alone, so the chart uses `--min-score 0.45` (default) where live detection uses 0.7. Check the chart against the record and edit the JSON.
  - **Chords.** [`chords.py`](pi/office-media/coach/chords.py) matches 8192-sample chroma frames against major, minor and power-chord templates that include each note's harmonics. On the Telecaster through the JAM on 2026-11-28 it named F, C, G, D, Am, Em, E5 and A5 in order; triads flicker to power chords as they decay, which the coach counts as a match.
  - **Song position.** [`align.py`](pi/office-media/coach/align.py) matches the last 6 s of the SMSL feed against `SONG.wav` every second (band onsets, 20 ms frames). On the Pi it found 6 s windows of the track with a guitar played over them within 0.04 s, in about 25 ms each. Two results in a row must agree: the guitar alone once matched the record's solo-guitar intro.
  - **Serving.** [`coach_server.py`](pi/office-media/coach/coach_server.py) serves Server-Sent Events on 127.0.0.1:8010; Caddy routes `/coach/*` to it with `flush_interval -1`.

To set it up on a fresh Pi (Sendspin set up as above):

```bash
sudo apt-get install -y --no-install-recommends guitarix pipewire-jack
sudo apt-get install -y caddy
git clone --depth 1 --filter=blob:none --sparse https://github.com/brummer10/guitarix.git ~/guitarix-webui-src
cd ~/guitarix-webui-src && git sparse-checkout set trunk/webui
git submodule update --init --depth 1 trunk/webui/bootplate
(cd trunk/webui/bootplate && git submodule update --init --depth 1)
git apply /path/to/guitarix-webui-wss.patch
cd /path/to/pi/office-media   # a copy of this repository's pi/office-media
cp guitarix-engine unix_tcp_bridge.py ~/.local/bin/ && chmod +x ~/.local/bin/guitarix-engine
cp guitarix-engine.service guitarix-webui.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now guitarix-engine.service guitarix-webui.service
sudo install -m 644 Caddyfile /etc/caddy/Caddyfile
sudo systemctl restart caddy
```

Then, from a Mac with Node 22 and this repository: `scripts/deploy_guitarix_ui.sh main`.

The web UI was cloned at guitarix commit `2a357f6`. Start a new engine instance at a low master level (`amp.out_master`, −50 to +4 dB): with the master at −2 dB the output peaked at 1.84, above full scale.

Known limits:

- Guitarix exposes no input meter over RPC. `maxlevel.left`/`maxlevel.right` measure the stereo rack output.
- `get_updates` with a non-float parameter id crashes the engine (`jsonrpc.cpp:1239-1241` upstream); anything calling RPC must send float meter ids only.
- The JAM's input gain is set on the JAM itself. On 2026-11-28 it clipped (0.0 dBFS peaks).

## Tests and CI

Run tests with `make test` (everything except gates) and `make gate` (gates only). Both accept `PYTEST_ARGS` to pass extra pytest arguments: `make test PYTEST_ARGS="-k audio"`.

Test markers:
- `stack`: needs the running stack; never skipped, fails without it
- `gate`: restarts the stack; run only via `make gate`, alone in its wave

Any skipped test fails the session. CI runs `ruff check .` and `pytest -m "not stack and not gate"` on every PR and every push to `main`.

Gates restart the stack. Never run `make down` or a gate while something else uses the stack. The five gates are:
- **V0**: the stack comes up, answers, restarts cleanly.
- **V1**: speech in, HA answers, speech out, over the WebSocket API, with three refusal checks.
- **V2**: the Ollama model persists across restart.
- **VC**: speech through the preferred `Claude` pipeline: the time is answered locally, a general question is answered by Claude, a typed "who is …" question is answered by Claude through the who-is automation and refused on `Local` without a service call, and a device command reaches Claude and triggers no service call.
- **VN**: Home Assistant over HTTPS through Caddy, trusting only `caddy-root.crt`: the frontend loads, the WebSocket API authenticates, text and spoken runs on `Claude` work, HA's stored HTTP config trusts only the local proxy, and Whisper, Piper and Ollama listen on 127.0.0.1 only. It needs `make ca` and `ha_configure_http.py` to have run.

Running `make gate` restarts the stack five times, once per gate. The V3 walkthrough measured 54.65 s for V0, V1 and V2; VC alone took 40.22 s in its verification run; all five took 207.23 s in VN's verification run. pytest prints no output for a gate until that gate finishes, which can make the run appear stalled for about 20 s at a time. Use `make gate PYTEST_ARGS="-s"` to see each gate's phase log live.

## Corrections to the setup doc

The frozen document `docs/home-ai-server-setup.md` describes the original manual setup. These differences apply here:

- HA reaches Whisper and Piper at `127.0.0.1`, not the LAN IP, because HA runs in host network mode.
- Whisper, Piper and Ollama publish their ports on `127.0.0.1` only, not on every interface, so they are not reachable from the LAN.
- A `caddy` service, not in the doc, serves HA over HTTPS; see [HTTPS access](#https-access).
- Data lives in `~/home-ai`, set by `HOME_AI_DATA`, not beside `compose.yaml`.
- `TZ`, `WHISPER_MODEL` and `PIPER_VOICE` come from `.env`.
- The `Local` pipeline's TTS language is `en_US`, because Piper lists voices only under `en_US`.
- HA 2026.9.3's pipeline API returns spoken replies as MP3 only. The V1 gate decodes them with the HA container's own `ffmpeg`.

## Known limitations

- `tiny-int8` Whisper transcribes Piper's replies poorly; "7:42 PM" came back as "740 2PM". Move to a larger model as the doc's section 10 suggests.
- The time question returns `action_done`, not `query_answer`, on HA 2026.9.3.
- Every test run prints a `DeprecationWarning` for `audioop` from the `wyoming` package (1.10.2, `wyoming/audio.py:12`), and the warning is harmless. The `wyoming` package imports `audioop` inside a `try` and falls back to its bundled `pyaudioop` when the import fails (`wyoming/audio.py:10-14`), so Python 3.13, which removes `audioop`, does not break it.

## Next: the router

Once the base pipeline works, add a custom router:

- request classification
- model selection
- fallback behavior
- tool access
- conversation context
- response normalization

The router is out of scope for this repository's first program and will be planned separately.
