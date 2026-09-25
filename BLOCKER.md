# BLOCKER: V0 (#6) — first `make up` cannot finish pulling images on this host

**Bucket:** on a missing capability
**Kind:** external
**Reference:** image registries over this host's IPv6 path (Docker Hub CDN `2600:9000:2011:9400:9:4855:aac0:93a1`, GitHub container blobs `2606:50c0:8003::154`); `make up` stderr in the two gate runs below
**Owner:** Ken (host operator: network / Docker daemon)
**Un-blocks when:** `make pull` (or `docker compose --env-file ~/home-ai/.env pull`) completes on this host for all four images, and `docker image ls` lists `ghcr.io/home-assistant/home-assistant:stable` and `ollama/ollama:latest`

## What was needed, and why

The gate's first step after `make init` is `make up`, which pulls the four
images. It failed twice, the same way each time, before any container was
created:

| Run | Command | `make up` time | Failure (stderr of `make up`) | Images pulled before failure |
|---|---|---|---|---|
| 1 | `make gate PYTEST_ARGS="-k v0 -ra -s"` | 196.2 s | `failed to copy: read tcp [2806:104e:c:1836:f241:140f:3019:122c]:57202->[2600:9000:2011:9400:9:4855:aac0:93a1]:443: read: connection timed out` | `rhasspy/wyoming-whisper` |
| 2 | same (the one re-run allowed for an infrastructure red) | 179.4 s | `failed to copy: read tcp [2806:104e:c:1836:f241:140f:3019:122c]:59200->[2606:50c0:8003::154]:443: read: connection timed out` | `rhasspy/wyoming-piper` |

Pytest summary, both runs: `1 failed, 29 deselected, 1 warning` (196.28 s, 179.44 s).
The failing assertion is `tests/gate/test_v0_stack.py:67` (`make up` exit status
0), reached from the first `make("up", timeout=FIRST_UP_TIMEOUT)` at line 217.

In run 2, layer `b060533c4dae` reached 1.852 GB before the connection timed out.
Both failures are TCP read timeouts on IPv6 connections to registry blob hosts. The shape is the same in both runs, so the
flake hypothesis is retired (contract §5). This is not a defect in
`compose.yaml` or the `Makefile`. Compose parsed the file, resolved the env
file, and started pulling all four images.

Probes from this host after run 2 (`curl -4` / `curl -6`, 20 s cap):

| Endpoint | IPv4 | IPv6 |
|---|---|---|
| `https://ghcr.io/v2/` | 401 in 0.48 s | resolve failure (curl exit 6) |
| `https://registry-1.docker.io/v2/` | 401 in 0.43 s | 401 in 2.48 s |
| `https://production.cloudflare.docker.com/` | 403 in 0.31 s | 403 in 0.33 s |

The endpoints answer small requests over both families. Large layer bodies
stall over IPv6 until the daemon's read times out.

State left behind: `~/home-ai/` and `~/home-ai/.env` exist (`make init`). No
container named `homeassistant`, `wyoming-whisper`, `wyoming-piper` or `ollama`
exists. `rhasspy/wyoming-whisper:latest` and `rhasspy/wyoming-piper:latest` are
in the local image store. The HA and Ollama images are not. The stack is **not**
running.

## Alternatives searched

- Re-run the gate a third time: contract §5 allows exactly one re-run for an infrastructure red, and a second identical red retires the flake hypothesis.
- Pre-pull the images from the gate worker (`docker pull` / `make pull`): this changes the host so the gate's own `make up` no longer does the pull the restatement covers, and it is an operator action on the shared Docker daemon, outside this lane.
- Force IPv4 for the daemon (`/etc/docker/daemon.json`, `/etc/gai.conf`) or add pull retries to the `Makefile`: host configuration and `Makefile` are outside this package's `allowedPaths`, and a gate that fixes instead of fails is not a gate.
- Raise the gate's `make up` timeout: the failure is a daemon-side read timeout that fails `make up` with exit 2 at about 3 minutes, well inside the 600 s budget. A longer budget does not change it.

## The ask

V0-net: How should this host get the four images? (a) The operator runs `make pull` until it succeeds, possibly on another network. (b) The operator makes the Docker daemon prefer IPv4 for registry traffic, then runs `make pull`. (c) A new package adds pull retries to the `Makefile`. : Recommend (b), then (a) to confirm. After that, re-dispatch V0 unchanged, alone in its wave. The gate's `make up` then starts the stack from local images, and the restart and readiness assertions run as written. : decide-by next coordinator cycle : cost-of-waiting: all of Phase 1 (#7–#13) and Phase 2 (#14–#15) stay undispatched, and no shared stack is running.
