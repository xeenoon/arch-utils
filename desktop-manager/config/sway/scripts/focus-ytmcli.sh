#!/usr/bin/env bash
set -euo pipefail

workspace="0:__ytmcli"
window_id="$(~/.config/sway/scripts/ytmcli-window-id.sh)"

if [[ -n "$window_id" ]]; then
  swaymsg "[con_id=$window_id] move container to workspace $workspace"
  swaymsg "[con_id=$window_id] floating disable"
  swaymsg "[con_id=$window_id] fullscreen enable"
  exec swaymsg "[con_id=$window_id] focus"
fi

swaymsg "workspace $workspace"
~/.config/sway/scripts/launch-ytmcli.sh &

for _ in {1..150}; do
  window_id="$(~/.config/sway/scripts/ytmcli-window-id.sh)"
  if [[ -n "$window_id" ]]; then
    swaymsg "[con_id=$window_id] move container to workspace $workspace"
    swaymsg "[con_id=$window_id] floating disable"
    swaymsg "[con_id=$window_id] fullscreen enable"
    exec swaymsg "[con_id=$window_id] focus"
  fi
  sleep 0.1
done

printf 'ytmcli did not create a Sway window within 15 seconds\n' >&2
exit 1
