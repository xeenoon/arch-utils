#!/usr/bin/env bash
set -euo pipefail

# Manages the sandbox's remote-view stack: wayvnc (raw VNC) plus noVNC (the
# http:// browser endpoint). Split out of entrypoint.sh so the view can be
# turned off and back on while the sandbox keeps running -- a native monitor
# attach (scripts/attach on the host) stops it over ssh, detach starts it
# again. Each service runs in its own process group (setsid) so stop also
# kills helpers (novnc_proxy spawns a websockify child).

RUN_DIR=/tmp/sandbox-view
LOG_DIR=/tmp/sandbox-logs
VNC_PORT="${SANDBOX_VNC_LISTEN_PORT:-5900}"
WEB_PORT="${SANDBOX_WEB_LISTEN_PORT:-6080}"

mkdir -p "$RUN_DIR" "$LOG_DIR"

svc_pid() {
  cat "$RUN_DIR/$1.pid" 2>/dev/null || true
}

svc_running() {
  local pid
  pid="$(svc_pid "$1")"
  [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null
}

start_view() {
  if ! svc_running wayvnc; then
    # Dedicated control socket: the default location can collide with a
    # stale/other wayvnc and abort the start ("already running").
    setsid wayvnc -S "$RUN_DIR/wayvncctl.sock" --output=HEADLESS-1 --render-cursor \
      0.0.0.0 "$VNC_PORT" \
      >> "$LOG_DIR/wayvnc.log" 2>&1 < /dev/null &
    echo $! > "$RUN_DIR/wayvnc.pid"
  fi
  if ! svc_running novnc; then
    setsid /opt/noVNC/utils/novnc_proxy --listen "$WEB_PORT" --vnc "127.0.0.1:$VNC_PORT" \
      >> "$LOG_DIR/novnc.log" 2>&1 < /dev/null &
    echo $! > "$RUN_DIR/novnc.pid"
  fi
}

stop_view() {
  local svc pid
  for svc in novnc wayvnc; do
    pid="$(svc_pid "$svc")"
    if [[ -n "$pid" ]]; then
      kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    fi
    rm -f "$RUN_DIR/$svc.pid"
  done
}

status_view() {
  if svc_running wayvnc && svc_running novnc; then
    echo on
    return 0
  fi
  echo off
  return 1
}

case "${1:-}" in
  start)
    start_view
    ;;
  stop)
    stop_view
    ;;
  status)
    status_view
    ;;
  *)
    echo "usage: sandbox-view start|stop|status" >&2
    exit 1
    ;;
esac
