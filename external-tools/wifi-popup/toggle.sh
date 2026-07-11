#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PID_FILE="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/wifi-popup.pid"
LOG_FILE="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/wifi-popup.log"
is_live() {
  [[ -f "$PID_FILE" ]] || return 1
  local pid
  pid="$(cat "$PID_FILE" 2>/dev/null || true)"
  [[ -n "$pid" ]] || return 1
  kill -0 "$pid" 2>/dev/null
}

close_popup() {
  if is_live; then
    kill "$(cat "$PID_FILE")" 2>/dev/null || true
  fi
  rm -f "$PID_FILE"
}

hide_bar() {
  swaymsg 'bar mainbar hidden_state hide' >/dev/null || true
}

launch_popup() {
  swaymsg 'bar mainbar hidden_state show' >/dev/null
  nohup python3 "$APP_DIR/wifi_popup.py" --center-bar >"$LOG_FILE" 2>&1 &
  echo "$!" > "$PID_FILE"
}

case "${1:-toggle}" in
  toggle)
    if is_live; then
      close_popup
      hide_bar
    else
      close_popup
      launch_popup
    fi
    ;;
  open)
    # Idempotent entry point for controls that should always reveal the popup.
    # Restarting also lets repeated test-button clicks prove that launch works.
    close_popup
    launch_popup
    ;;
  close)
    close_popup
    hide_bar
    ;;
  *)
    echo "usage: $0 {toggle|open|close}" >&2
    exit 1
    ;;
esac
