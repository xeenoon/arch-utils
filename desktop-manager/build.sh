#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
WAYBAR_LOG="${RUNTIME_DIR}/waybar-build.log"
DATA_ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/desktop-manager"
INSTALL_ROOT="$DATA_ROOT/current"

cd "$APP_DIR"

python_files=()
for file in *.py; do
  [[ -f "$file" ]] || continue
  python_files+=("$file")
done

shell_files=()
for file in *.sh popupctl; do
  [[ -f "$file" ]] || continue
  shell_files+=("$file")
done

pid_has_arg() {
  local pid="$1"
  local needle="$2"
  [[ -r "/proc/$pid/cmdline" ]] || return 1
  tr '\0' '\n' < "/proc/$pid/cmdline" 2>/dev/null | grep -Fx -- "$needle" >/dev/null 2>&1
}

kill_processes_for_arg() {
  local needle="$1"
  local signal_name="${2:-TERM}"
  local proc pid
  for proc in /proc/[0-9]*; do
    pid="${proc##*/}"
    if pid_has_arg "$pid" "$needle"; then
      kill "-$signal_name" "$pid" 2>/dev/null || true
    fi
  done
}

popupctl_daemon_supported() {
  # Ask popupctl itself rather than grepping its source for an exact case
  # pattern — that grep silently stopped matching the day a `codex` compat
  # alias got inserted into `daemon|launcher-daemon)`, which made this whole
  # restart step quietly no-op onto the weaker `warm` fallback (which never
  # kills a stale daemon) forever after. `daemon status` is read-only and
  # safe to probe with regardless of whether the daemon is up.
  local output
  output="$("$APP_DIR/popupctl" daemon status 2>&1 1>/dev/null)" || true
  [[ "$output" != *"usage:"* ]]
}

warn_if_stale_install() {
  local file="$1"
  local expected="$2"
  local label="$3"
  [[ -f "$file" ]] || return 0
  if ! grep -Eq 'popupctl|terminal_session\.py|chromium_session/bin/chromium-with-session|clipboard_popup\.py|tmux-resurrect' "$file"; then
    return 0
  fi
  if ! grep -Fq -- "$expected" "$file"; then
    echo "warning: $label at $file still points at an older checkout; run ./deploy.sh" >&2
  fi
}

echo "==> Validating Python"
if ((${#python_files[@]} > 0)); then
  python3 -m py_compile "${python_files[@]}"
fi
if [[ -d chromium_session ]]; then
  python3 -m compileall -q chromium_session
fi
if [[ -d proof ]]; then
  python3 -m compileall -q proof -x '(^|/)artifacts/'
fi

echo "==> Validating shell wrappers"
if ((${#shell_files[@]} > 0)); then
  bash -n "${shell_files[@]}"
fi
for wrapper in terminal-launch chromium_session/bin/*; do
  [[ -f "$wrapper" ]] || continue
  bash -n "$wrapper"
done

echo "==> Validating Chromium extension and Sway integration"
if [[ -f chromium_session/extension/service_worker.js ]]; then
  node --check chromium_session/extension/service_worker.js
fi
if [[ -f chromium_session/extension/content_checkpoint.js ]]; then
  node --check chromium_session/extension/content_checkpoint.js
fi
if [[ -f chromium_session/extension/manifest.json ]]; then
  python3 -m json.tool chromium_session/extension/manifest.json >/dev/null
fi
if [[ -f config/waybar/config ]]; then
  python3 -m json.tool config/waybar/config >/dev/null
fi
if [[ -f config/sway/config ]]; then
  sway --validate --config config/sway/config >/dev/null 2>&1 || \
    echo "warning: sway validation skipped (headless or unsupported environment)" >&2
fi

warn_if_stale_install "$HOME/.config/sway/config" "$INSTALL_ROOT/popupctl" "installed sway config"
warn_if_stale_install "$HOME/.config/waybar/config" "$INSTALL_ROOT/popupctl toggle launcher" "installed waybar config"
warn_if_stale_install "$HOME/.tmux.conf" "$INSTALL_ROOT/vendor/tmux-resurrect/resurrect.tmux" "installed tmux config"

echo "==> Stopping popup processes from this repo"
for file in wifi_popup.py bluetooth_popup.py usb_popup.py volume_popup.py launcher_popup.py; do
  if [[ -f "$APP_DIR/$file" ]]; then
    kill_processes_for_arg "$APP_DIR/$file" TERM
  fi
done
sleep 0.15
for file in wifi_popup.py bluetooth_popup.py usb_popup.py volume_popup.py launcher_popup.py; do
  if [[ -f "$APP_DIR/$file" ]]; then
    kill_processes_for_arg "$APP_DIR/$file" KILL
  fi
done

rm -f \
  "$RUNTIME_DIR"/wifi-popup.pid \
  "$RUNTIME_DIR"/bluetooth-popup.pid \
  "$RUNTIME_DIR"/volume-popup.pid \
  "$RUNTIME_DIR"/launcher-popup.pid \
  "$RUNTIME_DIR"/launcher-popup-daemon.pid \
  "$RUNTIME_DIR"/waybar-popup-active

echo "==> Reloading waybar"
# waybar is owned by sway's `bar { swaybar_command waybar }`. Starting our own
# `nohup waybar` here spawned a SECOND, sway-unmanaged instance that raced the
# managed one and tore the bar (double-rendered clock etc). Reload config +
# style in place with SIGUSR2 instead; if somehow none is running, poke sway to
# respawn its bar. Never launch a standalone waybar from here.
if pgrep -x waybar >/dev/null 2>&1; then
  pkill -USR2 -x waybar 2>/dev/null || true
else
  swaymsg bar mainbar swaybar_command waybar >/dev/null 2>&1 || true
fi
sleep 0.3

echo "==> Restarting optional background services for this checkout"
# popupd hosts every popup window in one resident process, prebuilt at
# startup. `warm` only spawns it when absent, so an already-running daemon
# keeps serving stale code — restart it so edits to *_popup.py take effect.
if [[ -f "$APP_DIR/popupctl" ]] && popupctl_daemon_supported; then
  # Ask Sway to own the long-lived process. Some build runners reap every
  # descendant of this shell even when popupctl uses nohup, which otherwise
  # leaves the validated power menu dead as soon as the build command exits.
  "$APP_DIR/popupctl" daemon stop || true
  printf -v popupctl_command '%q' "$APP_DIR/popupctl"
  if [[ -n "${SWAYSOCK:-}" ]] && swaymsg \
    "exec --no-startup-id $popupctl_command daemon start" >/dev/null 2>&1; then
    for _ in {1..100}; do
      "$APP_DIR/popupctl" daemon status >/dev/null 2>&1 && break
      sleep 0.05
    done
  fi
  "$APP_DIR/popupctl" daemon status >/dev/null 2>&1 || \
    "$APP_DIR/popupctl" daemon start || true
elif [[ -f "$APP_DIR/popupctl" ]]; then
  "$APP_DIR/popupctl" warm || true
fi

if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "Build complete for $(git rev-parse --short HEAD)"
else
  echo "Build complete"
fi
echo "Waybar log: $WAYBAR_LOG"
