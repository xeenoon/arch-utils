#!/usr/bin/env bash
set -euo pipefail

# Keep the Sway binding independent of the desktop-manager checkout.  The
# bootstrap launcher owns the Python virtual environment and starts the GTK
# reference client; GTK activates the existing instance on repeated launches.
ytmcli_dir="${YTMCLI_DIR:-$HOME/repos/yt_music}"
launcher="$ytmcli_dir/bootstrap-yt-app"

if [[ ! -x "$launcher" ]]; then
  printf 'ytmcli launcher not found: %s\n' "$launcher" >&2
  exit 1
fi

exec "$launcher"
