#!/usr/bin/env bash
# Build nodots-guitarix-ui at a git ref and install it on the office-media Pi.
#
# Usage: scripts/deploy_guitarix_ui.sh <git ref> [ssh host]
#
# The Pi has no Node, so the build runs here. The result goes to ~/guitarix-web on
# the Pi, which guitarix-webui.service (websockify) serves behind Caddy's login;
# ~/guitarix-web/legacy links to upstream's web UI. VERSION records the commit.
set -euo pipefail

REF="${1:?usage: deploy_guitarix_ui.sh <git ref> [ssh host]}"
HOST="${2:-office-media}"
REPO="${GUITARIX_UI_REPO:-https://github.com/nodots/nodots-guitarix-ui.git}"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

git clone --quiet "$REPO" "$WORK/src"
git -C "$WORK/src" checkout --quiet --detach "$REF"
SHA="$(git -C "$WORK/src" rev-parse HEAD)"

(cd "$WORK/src" && npm ci --no-audit --no-fund && npm run build)
if [[ ! -f "$WORK/src/dist/index.html" ]]; then
    echo "deploy_guitarix_ui: build at $SHA produced no dist/index.html" >&2
    exit 1
fi
printf '%s\n' "$SHA" > "$WORK/src/dist/VERSION"

# shellcheck disable=SC2016  # $HOME expands on the Pi
ssh "$HOST" 'mkdir -p "$HOME/guitarix-web" && ln -sfn "$HOME/guitarix-webui-src/trunk/webui" "$HOME/guitarix-web/legacy"'
rsync -a --delete --exclude /legacy "$WORK/src/dist/" "$HOST:guitarix-web/"

echo "deployed nodots-guitarix-ui $SHA to $HOST:~/guitarix-web"
