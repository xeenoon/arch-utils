#!/usr/bin/env bash
set -euo pipefail

# Keep the Sway binding independent of the desktop-manager checkout.  The
# bootstrap launcher owns the Python virtual environment and starts the GTK
# reference client; GTK activates the existing instance on repeated launches.
state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/desktop-manager"
log_file="$state_dir/launch-ytmcli.log"
mkdir -p "$state_dir"
exec >>"$log_file" 2>&1

ytmcli_dir="${YTMCLI_DIR:-$HOME/repos/yt_music}"
launcher="$ytmcli_dir/bootstrap-yt-app"

printf '%s Super+Y launcher invoked; target=%s\n' "$(date --iso-8601=seconds)" "$launcher"

if [[ ! -x "$launcher" ]]; then
  printf 'ytmcli launcher not found: %s\n' "$launcher" >&2
  exit 1
fi

exec "$launcher"
