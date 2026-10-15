#!/usr/bin/env bash
set -euo pipefail

ytmcli_dir="${YTMCLI_DIR:-$HOME/repos/yt_music}"
process="$ytmcli_dir/.venv/bin/python -m ytmcli.gui"

pgrep -f -- "$process" >/dev/null && exit 0

# Start normally, then send the resulting window to Sway's scratchpad. The
# Waybar image module provides the sole, clickable entry point without leaving
# a background workspace for Waybar to display.
~/.config/sway/scripts/launch-ytmcli.sh &

for _ in {1..300}; do
  window_id="$(~/.config/sway/scripts/ytmcli-window-id.sh)"
  if [[ -n "$window_id" ]]; then
    swaymsg "[con_id=$window_id] move scratchpad"
    exit 0
  fi
  sleep 0.1
done

printf 'ytmcli did not create a Sway window within 30 seconds\n' >&2
exit 1
