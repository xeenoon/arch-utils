#!/usr/bin/env bash
set -euo pipefail

ytmcli_dir="${YTMCLI_DIR:-$HOME/repos/yt_music}"
process="$ytmcli_dir/.venv/bin/python -m ytmcli.gui"

pgrep -f -- "$process" >/dev/null && exit 0

# Start normally, then move the resulting window to a background workspace.
# Unlike scratchpad, this preserves normal tiling when Mod+Y later brings it
# into the active workspace.
~/.config/sway/scripts/launch-ytmcli.sh &

for _ in {1..300}; do
  window_id="$(~/.config/sway/scripts/ytmcli-window-id.sh)"
  if [[ -n "$window_id" ]]; then
    swaymsg "[con_id=$window_id] move container to workspace __ytmcli_background"
    exit 0
  fi
  sleep 0.1
done

printf 'ytmcli did not create a Sway window within 30 seconds\n' >&2
exit 1
