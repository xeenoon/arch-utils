#!/usr/bin/env bash
set -euo pipefail

for _ in {1..150}; do
  window_id="$(~/.config/sway/scripts/ytmcli-window-id.sh)"
  [[ -n "$window_id" ]] && break
  sleep 0.1
done

if [[ -n "$window_id" ]]; then
  current_workspace="$(swaymsg -t get_workspaces | python3 -c '
import json
import sys

for workspace in json.load(sys.stdin):
    if workspace.get("focused"):
        print(workspace["name"])
        break
')"
  swaymsg "[con_id=$window_id] move container to workspace $current_workspace"
  exec swaymsg "[con_id=$window_id] focus"
fi

exec ~/.config/sway/scripts/launch-ytmcli.sh
