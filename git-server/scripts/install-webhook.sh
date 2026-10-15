#!/usr/bin/env bash
# Install/refresh the webhook listener as a user systemd service.
# Idempotent: safe to re-run after editing scripts/webhook-listener.py or
# systemd/git-server-webhook.service.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SECRETS="$REPO_DIR/.secrets"
UNIT_DST="$HOME/.config/systemd/user"

export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=${XDG_RUNTIME_DIR}/bus}"

if [[ ! -f "$SECRETS" ]]; then
  echo "missing $SECRETS (run scripts/install.sh first)" >&2
  exit 1
fi

# 1. Mint a webhook secret if one doesn't exist yet -- register-webhook.sh needs
#    the same value to configure each repo's webhook.
if ! grep -q '^WEBHOOK_SECRET=' "$SECRETS"; then
  echo "WEBHOOK_SECRET=$(openssl rand -hex 32)" >> "$SECRETS"
  echo "generated WEBHOOK_SECRET in $SECRETS"
fi

# 2. Install the unit with this checkout's absolute path and (re)start it.
mkdir -p "$UNIT_DST"
sed "s|__REPO_DIR__|$REPO_DIR|g" \
  "$REPO_DIR/systemd/git-server-webhook.service" \
  > "$UNIT_DST/git-server-webhook.service"
systemctl --user daemon-reload
systemctl --user enable --now git-server-webhook.service
systemctl --user status --no-pager git-server-webhook.service
