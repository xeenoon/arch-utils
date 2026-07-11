#!/usr/bin/env bash
# Install/refresh the Forgejo quadlet and bring it up under rootless systemd.
# Idempotent: safe to re-run after editing quadlet/forgejo.container.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_DST="$HOME/.config/containers/systemd"

# systemctl --user needs these when invoked non-interactively (e.g. from a script/agent).
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=${XDG_RUNTIME_DIR}/bus}"

# 1. Start the user session at boot without an interactive login.
if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || echo no)" != "yes" ]; then
  echo "Enabling linger for $USER ..."
  loginctl enable-linger "$USER" || sudo loginctl enable-linger "$USER"
fi

# 2. Install the quadlet (copy, so the systemd generator always reads a real file).
mkdir -p "$UNIT_DST"
cp "$REPO_DIR/quadlet/forgejo.container" "$UNIT_DST/forgejo.container"

# 3. Generate + (re)start the unit.
systemctl --user daemon-reload
systemctl --user restart forgejo.service
echo "Waiting for Forgejo on http://localhost:3000 ..."
for i in $(seq 1 60); do
  if curl -sf http://localhost:3000/api/healthz >/dev/null 2>&1; then
    echo "Forgejo is up."
    exit 0
  fi
  sleep 2
done
echo "Timed out waiting for Forgejo; check: systemctl --user status forgejo" >&2
exit 1
