# Home AI Server Setup

This document sets up a local development stack for experimenting with the server side of a home AI voice system on a Linux computer.

The initial stack is:

- Home Assistant
- Wyoming Whisper
- Wyoming Piper
- Ollama

This gives you a local speech-to-text → Home Assistant intent → text-to-speech pipeline, plus a local LLM server for later integration.

## 1. Create a working directory

```bash
mkdir -p ~/home-ai/{homeassistant,whisper,piper,ollama}
cd ~/home-ai
```

## 2. Create `compose.yaml`

Create `~/home-ai/compose.yaml` with:

```yaml
services:
  homeassistant:
    container_name: homeassistant
    image: ghcr.io/home-assistant/home-assistant:stable
    network_mode: host
    privileged: true
    restart: unless-stopped
    stop_grace_period: 60s
    environment:
      TZ: America/Mexico_City
    volumes:
      - ./homeassistant:/config
      - /etc/localtime:/etc/localtime:ro
      - /run/dbus:/run/dbus:ro

  whisper:
    container_name: wyoming-whisper
    image: rhasspy/wyoming-whisper
    restart: unless-stopped
    command:
      - --model
      - tiny-int8
      - --language
      - en
    ports:
      - "10300:10300"
    volumes:
      - ./whisper:/data

  piper:
    container_name: wyoming-piper
    image: rhasspy/wyoming-piper
    restart: unless-stopped
    command:
      - --voice
      - en_US-lessac-medium
    ports:
      - "10200:10200"
    volumes:
      - ./piper:/data

  ollama:
    container_name: ollama
    image: ollama/ollama
    restart: unless-stopped
    ports:
      - "11434:11434"
    volumes:
      - ./ollama:/root/.ollama
```

## 3. Start the stack

```bash
docker compose up -d
```

Then verify:

```bash
docker compose ps
```

You should see four running containers:

- `homeassistant`
- `wyoming-whisper`
- `wyoming-piper`
- `ollama`

## 4. Open Home Assistant

Open:

```text
http://localhost:8123
```

Complete the normal Home Assistant onboarding.

## 5. Add Whisper and Piper to Home Assistant

In Home Assistant:

```text
Settings
→ Devices & services
→ Add Integration
→ Wyoming Protocol
```

Add Whisper:

```text
host: <your computer's LAN IP>
port: 10300
```

Add Piper:

```text
host: <your computer's LAN IP>
port: 10200
```

They may also be discovered automatically.

## 6. Create an Assist pipeline

Configure an Assist pipeline with:

```text
STT: Whisper
Conversation agent: Home Assistant
TTS: Piper
```

At this point the local path is:

```text
speech
  ↓
Whisper
  ↓
Home Assistant intent handling
  ↓
Piper
  ↓
speech
```

## 7. Verify Ollama

Check the API:

```bash
curl http://localhost:11434/api/tags
```

Then install a small model for testing:

```bash
docker exec -it ollama ollama pull qwen3:8b
```

Run it interactively:

```bash
docker exec -it ollama ollama run qwen3:8b
```

This is just to verify the model server. The router layer can be added later.

## 8. Initial development milestone

The first useful milestone is:

```text
browser / voice client
        ↓
Home Assistant
        ↓
Whisper :10300
        ↓
Home Assistant conversation
        ↓
Piper :10200
```

Do not add a custom routing layer yet. First establish a known-good local voice pipeline.

## 9. Next architecture step

Once the base pipeline works, add a custom router:

```text
                 ┌── deterministic Home Assistant intent
speech → STT → router
                 └── Ollama / other LLM
```

The router should eventually own:

- request classification
- model selection
- fallback behavior
- tool access
- conversation context
- response normalization

But it is intentionally omitted from the first setup.

## 10. Notes

### Whisper model

Start with:

```text
tiny-int8
```

This is a low-cost sanity check rather than the final STT configuration.

Once the stack works reliably, move to a larger or GPU-backed model based on the machine's available hardware.

### Docker

For this Linux development setup, prefer Docker Engine rather than Docker Desktop.

### Home Assistant installation model

Home Assistant Container is appropriate here because Whisper, Piper, Ollama, and later custom services are being managed directly as separate containers.

The lack of Home Assistant OS add-ons is not a disadvantage for this development architecture.

## 11. Useful commands

Start:

```bash
docker compose up -d
```

Stop:

```bash
docker compose down
```

View status:

```bash
docker compose ps
```

View logs:

```bash
docker compose logs -f
```

View one service:

```bash
docker compose logs -f homeassistant
docker compose logs -f whisper
docker compose logs -f piper
docker compose logs -f ollama
```

Restart one service:

```bash
docker compose restart whisper
```

Update container images:

```bash
docker compose pull
docker compose up -d
```

## 12. Directory layout

After setup:

```text
~/home-ai/
├── compose.yaml
├── homeassistant/
├── whisper/
├── piper/
└── ollama/
```

These directories persist configuration and model data across container restarts.
