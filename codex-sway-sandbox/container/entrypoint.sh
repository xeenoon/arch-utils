#!/usr/bin/env bash
set -euo pipefail

export HOME="${HOME:-/home/sandbox}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp/xdg-runtime}"
export XDG_CURRENT_DESKTOP="${XDG_CURRENT_DESKTOP:-sway}"
export XDG_SESSION_TYPE="${XDG_SESSION_TYPE:-wayland}"
export WLR_BACKENDS="${WLR_BACKENDS:-headless}"
export WLR_HEADLESS_OUTPUTS="${WLR_HEADLESS_OUTPUTS:-1}"
export WLR_LIBINPUT_NO_DEVICES="${WLR_LIBINPUT_NO_DEVICES:-1}"
export WLR_RENDERER="${WLR_RENDERER:-pixman}"
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-1}"
export SWAYSOCK="${SWAYSOCK:-$XDG_RUNTIME_DIR/sway-ipc.sock}"
export SWAY_DISPLAY_SIZE="${SWAY_DISPLAY_SIZE:-1600x900}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"
export SANDBOX_PROFILE="${SANDBOX_PROFILE:-desktop-manager}"
export SANDBOX_SESSION=1
export SANDBOX_DESKTOP_MANAGER_DIR="${SANDBOX_DESKTOP_MANAGER_DIR:-/opt/desktop-manager}"
export SANDBOX_WEB_LISTEN_PORT="${SANDBOX_WEB_LISTEN_PORT:-6080}"
export SANDBOX_VNC_LISTEN_PORT="${SANDBOX_VNC_LISTEN_PORT:-5900}"
export SANDBOX_SSH_LISTEN_PORT="${SANDBOX_SSH_LISTEN_PORT:-2222}"
export SANDBOX_SERVICE_LISTEN_ADDRESS="${SANDBOX_SERVICE_LISTEN_ADDRESS:-0.0.0.0}"
export SANDBOX_CONTAINER_NAME="${SANDBOX_CONTAINER_NAME:-sandbox}"
export TMUX_RESURRECT_DIR="${TMUX_RESURRECT_DIR:-$SANDBOX_DESKTOP_MANAGER_DIR/vendor/tmux-resurrect}"

mkdir -p \
  "$XDG_RUNTIME_DIR" \
  "$HOME/.cache" \
  "$HOME/.config/sway" \
  "$HOME/.config/waybar" \
  "$HOME/.local/bin" \
  "$HOME/.ssh" \
  /tmp/sandbox-logs \
  /tmp/ssh-host-keys \
  /workspace
chmod 700 "$XDG_RUNTIME_DIR" "$HOME/.ssh"

cleanup() {
  if [[ -n "${usbmuxd_pid:-}" ]]; then
    kill "$usbmuxd_pid" 2>/dev/null || true
  fi
  if [[ -n "${tmux_resurrect_autosave_pid:-}" ]]; then
    kill "$tmux_resurrect_autosave_pid" 2>/dev/null || true
  fi
  if [[ -n "${forge_relay_pid:-}" ]]; then
    kill "$forge_relay_pid" 2>/dev/null || true
  fi
  if [[ -n "${sshd_pid:-}" ]]; then
    kill "$sshd_pid" 2>/dev/null || true
  fi
  /usr/local/bin/sandbox-view stop >/dev/null 2>&1 || true
  if [[ -n "${sway_pid:-}" ]]; then
    kill "$sway_pid" 2>/dev/null || true
  fi
}

trap cleanup EXIT INT TERM

prepare_headless_overlay() {
  sed "s/__DISPLAY_SIZE__/$SWAY_DISPLAY_SIZE/g" \
    /etc/sway/headless-overlay.template > "$HOME/.config/sway/sandbox-headless.conf"
}

prepare_minimal_profile() {
  sed "s/__DISPLAY_SIZE__/$SWAY_DISPLAY_SIZE/g" \
    /etc/sway/config.template > "$HOME/.config/sway/config"
  cp /etc/waybar/config.jsonc "$HOME/.config/waybar/config.jsonc"
  cp /etc/waybar/style.css "$HOME/.config/waybar/style.css"
  python3 - "$HOME/.config/waybar/config.jsonc" "$SANDBOX_CONTAINER_NAME" <<'PY'
import json
import sys

path = sys.argv[1]
container_name = sys.argv[2]
with open(path, encoding="utf-8") as stream:
    config = json.load(stream)
config["clock"] = {"format": f"sandbox: {container_name}"}
with open(path, "w", encoding="utf-8") as stream:
    json.dump(config, stream, indent=2)
    stream.write("\n")
PY
}

seed_agent_auth() {
  # Seed Claude/Codex logins from the host (mounted read-only at
  # /run/host-auth) into the persistent, writable sandbox home. Copied once so
  # tokens can refresh in here without ever modifying the host's real
  # credentials. Delete a seeded file to re-pull it from the host next start.
  if [[ -f /run/host-auth/codex-auth.json ]]; then
    mkdir -p "$HOME/.codex"
    [[ -f "$HOME/.codex/auth.json" ]] \
      || cp /run/host-auth/codex-auth.json "$HOME/.codex/auth.json" 2>/dev/null || true
    chmod 600 "$HOME/.codex/auth.json" 2>/dev/null || true
    if [[ ! -f "$HOME/.codex/config.toml" ]]; then
      # Force full autonomy at the top of the file (top-level keys, before any
      # [table] section), then inherit the host's model/config below with any
      # conflicting keys stripped. Makes even a direct codex.js call autonomous.
      {
        echo '# Sandbox autonomy defaults (added by entrypoint)'
        echo 'approval_policy = "never"'
        echo 'sandbox_mode = "danger-full-access"'
        echo
      } > "$HOME/.codex/config.toml"
    fi
  fi

  if [[ -f /run/host-auth/claude-credentials.json ]]; then
    mkdir -p "$HOME/.claude"
    [[ -f "$HOME/.claude/.credentials.json" ]] \
      || cp /run/host-auth/claude-credentials.json "$HOME/.claude/.credentials.json" 2>/dev/null || true
    chmod 600 "$HOME/.claude/.credentials.json" 2>/dev/null || true
  fi

  if [[ -f /run/host-auth/claude-identity.json && ! -f "$HOME/.claude.json" ]]; then
    cp /run/host-auth/claude-identity.json "$HOME/.claude.json"
    chmod 600 "$HOME/.claude.json" 2>/dev/null || true
  fi

  if [[ -f /run/host-auth/gitconfig && ! -f "$HOME/.gitconfig" ]]; then
    cp /run/host-auth/gitconfig "$HOME/.gitconfig"
    chmod 600 "$HOME/.gitconfig"
  fi
}

seed_codex_builtin_skills() {
  local source="/usr/local/share/codex-sway-sandbox/skills/ui-tooling"
  local target="$HOME/.codex/skills/ui-tooling"

  if [[ -d "$source" ]]; then
    mkdir -p "$(dirname "$target")"
    rm -rf "$target"
    cp -a "$source" "$target"
  fi
}

prepare_desktop_manager_profile() {
  if [[ ! -d "$SANDBOX_DESKTOP_MANAGER_DIR" ]]; then
    echo "desktop-manager repo not mounted at $SANDBOX_DESKTOP_MANAGER_DIR" >&2
    exit 1
  fi

  "$SANDBOX_DESKTOP_MANAGER_DIR/deploy.sh" > /tmp/sandbox-logs/deploy.log 2>&1
  python3 - "$HOME/.config/waybar/config" "${SANDBOX_BATTERY:-0}" "$SANDBOX_CONTAINER_NAME" <<'PY'
import json
import sys

path = sys.argv[1]
battery_enabled = sys.argv[2].lower() in {"1", "true", "yes", "on"}
container_name = sys.argv[3]
with open(path, encoding="utf-8") as stream:
    config = json.load(stream)
for bar in config:
    tray = bar.get("group/tray")
    if tray:
        hidden = {"custom/keepass", "custom/launcher", "custom/brightness"}
        if not battery_enabled:
            hidden.add("custom/battery")
        tray["modules"] = [module for module in tray.get("modules", [])
                           if module not in hidden]
    if "clock" in bar:
        bar["clock"] = {"format": f"sandbox: {container_name}"}
with open(path, "w", encoding="utf-8") as stream:
    json.dump(config, stream, indent=2)
    stream.write("\n")
PY
  cat >> "$HOME/.config/waybar/style.css" <<'EOF'

/* Give the sandbox strip 10px more shoulder on each outer edge. */
window#waybar.mainbar > box { min-width: 760px; }
#workspaces { padding-left: 18px; }
#tray { padding-right: 12px; }
EOF
  if ! grep -Fq "$HOME/.config/sway/sandbox-headless.conf" "$HOME/.config/sway/config"; then
    printf '\ninclude %s\n' "$HOME/.config/sway/sandbox-headless.conf" >> "$HOME/.config/sway/config"
  fi
}

prepare_audio_access() {
  # Mounted by scripts/start at these staging paths when --audio was passed
  # (see the "opt-in host device passthrough" block there). Point client
  # libraries at them explicitly instead of the default $XDG_RUNTIME_DIR
  # lookup path, since that directory is created fresh by this script below.
  if [[ -S /run/sandbox-audio/pipewire-0 ]]; then
    export PIPEWIRE_REMOTE=/run/sandbox-audio/pipewire-0
  fi
  if [[ -S /run/sandbox-audio/pulse/native ]]; then
    export PULSE_SERVER=unix:/run/sandbox-audio/pulse/native
  fi
}

prepare_ssh_access() {
  if [[ -f /run/sandbox-client-key.pub ]]; then
    install -m 600 /run/sandbox-client-key.pub "$HOME/.ssh/authorized_keys"
  fi

  if [[ -f /run/sandbox-ssh/host_ed25519_key ]]; then
    install -m 600 /run/sandbox-ssh/host_ed25519_key /tmp/ssh-host-keys/ssh_host_ed25519_key
  fi
  if [[ -f /run/sandbox-ssh/host_ed25519_key.pub ]]; then
    install -m 644 /run/sandbox-ssh/host_ed25519_key.pub /tmp/ssh-host-keys/ssh_host_ed25519_key.pub
  fi
}

# Written after sway is up because its client socket name is auto-selected.
write_ssh_environment() {
  {
    cat <<EOF
DBUS_SESSION_BUS_ADDRESS=$DBUS_SESSION_BUS_ADDRESS
HOME=$HOME
SWAYSOCK=$SWAYSOCK
WAYLAND_DISPLAY=$WAYLAND_DISPLAY
XDG_CURRENT_DESKTOP=$XDG_CURRENT_DESKTOP
XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR
XDG_SESSION_TYPE=$XDG_SESSION_TYPE
SANDBOX_WEB_LISTEN_PORT=$SANDBOX_WEB_LISTEN_PORT
SANDBOX_VNC_LISTEN_PORT=$SANDBOX_VNC_LISTEN_PORT
SANDBOX_SSH_LISTEN_PORT=$SANDBOX_SSH_LISTEN_PORT
SANDBOX_SESSION=$SANDBOX_SESSION
SANDBOX_CONTAINER_NAME=$SANDBOX_CONTAINER_NAME
SANDBOX_BATTERY=${SANDBOX_BATTERY:-0}
SANDBOX_WIFI=${SANDBOX_WIFI:-0}
EOF
    [[ -n "${PIPEWIRE_REMOTE:-}" ]] && echo "PIPEWIRE_REMOTE=$PIPEWIRE_REMOTE"
    [[ -n "${PULSE_SERVER:-}" ]] && echo "PULSE_SERVER=$PULSE_SERVER"
  } > "$HOME/.ssh/environment"
  chmod 600 "$HOME/.ssh/environment"
}

prepare_shell_profile() {
  # `ssh host command` runs a non-login, non-interactive shell (how
  # scripts/open's /workspace/.agent/enter gets invoked -- it explicitly
  # re-execs itself as `bash --rcfile .../bashrc -i` at the end for that
  # session). But a plain `ssh host` with no command -- e.g. reattaching to an
  # existing instance via `./sandbox <name>` -- starts a login shell instead,
  # which reads ~/.bash_profile, not ~/.bashrc. Without this, that session
  # never gets .agent/bin on PATH or the `close` function. Only write it once
  # so we don't clobber anything the agent or a later session adds here.
  if [[ ! -f "$HOME/.bash_profile" ]]; then
    cat > "$HOME/.bash_profile" <<'EOF'
[ -f "$HOME/.bashrc" ] && . "$HOME/.bashrc"
[ -f /workspace/.agent/bashrc ] && . /workspace/.agent/bashrc
EOF
  fi
}

prepare_tmux_resurrect() {
  local tmux_conf="$HOME/.tmux.conf"

  if [[ ! -d "$TMUX_RESURRECT_DIR" ]]; then
    return
  fi

  mkdir -p "$HOME/.tmux/resurrect"
  touch "$tmux_conf"
  if ! grep -Fq "sandbox tmux-resurrect defaults" "$tmux_conf"; then
    cat >> "$tmux_conf" <<EOF

# sandbox tmux-resurrect defaults
set -g @resurrect-dir '~/.tmux/resurrect'
set -g @resurrect-capture-pane-contents 'on'
run-shell -b "$TMUX_RESURRECT_DIR/resurrect.tmux"
EOF
  fi
}

start_tmux_resurrect_autosave() {
  if [[ ! -x "$TMUX_RESURRECT_DIR/scripts/save.sh" ]]; then
    return
  fi

  (
    while sleep "${SANDBOX_TMUX_RESURRECT_SAVE_INTERVAL:-300}"; do
      tmux has-session >/dev/null 2>&1 || continue
      target_session="$(tmux list-sessions -F '#{session_name}' 2>/dev/null | head -n 1)"
      [[ -n "$target_session" ]] || continue
      socket_path="$(tmux display-message -p -t "$target_session:" '#{socket_path}' 2>/dev/null || true)"
      pane_id="$(tmux display-message -p -t "$target_session:" '#{pane_id}' 2>/dev/null || true)"
      pane_id="${pane_id#%}"
      [[ -n "$socket_path" && "$pane_id" =~ ^[0-9]+$ ]] || continue
      TMUX="$socket_path,$$,$pane_id" "$TMUX_RESURRECT_DIR/scripts/save.sh" quiet \
        >/tmp/sandbox-logs/tmux-resurrect-save.log 2>&1 || true
    done
  ) &
  tmux_resurrect_autosave_pid=$!
}

start_sshd() {
  if [[ ! -f /tmp/ssh-host-keys/ssh_host_ed25519_key ]]; then
    return
  fi
  # -e sends sshd's own errors (e.g. "Bind to port ... failed") to stderr and
  # thus into sshd.log; without it they go to syslog, which doesn't exist in
  # here, and a dying sshd leaves no trace at all.
  /usr/bin/sshd -D -e \
    -f /etc/ssh/sshd_config \
    -o "Port=$SANDBOX_SSH_LISTEN_PORT" \
    -o "ListenAddress=$SANDBOX_SERVICE_LISTEN_ADDRESS" \
    -o "AllowTcpForwarding=local" \
    -o "PermitOpen=127.0.0.1:$SANDBOX_WEB_LISTEN_PORT 127.0.0.1:$SANDBOX_VNC_LISTEN_PORT" \
    > /tmp/sandbox-logs/sshd.log 2>&1 &
  sshd_pid=$!
}

has_apple_usb_grant() {
  python3 - /run/sandbox-devices/devices.json <<'PY'
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as stream:
        devices = json.load(stream).get("devices", [])
except (FileNotFoundError, json.JSONDecodeError, OSError):
    raise SystemExit(1)

for device in devices:
    parts = str(device.get("id", "")).split(":", 3)
    if device.get("kind") == "usb" and len(parts) >= 3 and parts[1].lower() == "05ac":
        raise SystemExit(0)
raise SystemExit(1)
PY
}

start_usbmuxd() {
  if ! has_apple_usb_grant; then
    return
  fi
  if ! command -v usbmuxd >/dev/null; then
    echo "sandbox: Apple USB device granted, but usbmuxd is not installed" >&2
    return
  fi

  # usbmuxd's standard pairing directory is an image-provided symlink into
  # the persistent sandbox home. The daemon needs root for its /run socket and
  # preserves the container's supplementary device groups for rootless Podman.
  mkdir -p "$HOME/.local/share/usbmuxd/lockdown"
  sudo -n -P /usr/bin/usbmuxd -f -v \
    > /tmp/sandbox-logs/usbmuxd.log 2>&1 &
  usbmuxd_pid=$!

  for _ in $(seq 1 50); do
    if [[ -S /var/run/usbmuxd ]]; then
      return
    fi
    if ! kill -0 "$usbmuxd_pid" 2>/dev/null; then
      break
    fi
    sleep 0.1
  done

  echo "sandbox: usbmuxd failed to create /var/run/usbmuxd; last log lines:" >&2
  tail -n 20 /tmp/sandbox-logs/usbmuxd.log >&2 || true
  usbmuxd_pid=""
}

prepare_headless_overlay
prepare_audio_access
prepare_ssh_access
prepare_shell_profile
prepare_tmux_resurrect

case "$SANDBOX_PROFILE" in
  desktop-manager)
    prepare_desktop_manager_profile
    ;;
  minimal)
    prepare_minimal_profile
    ;;
  *)
    echo "unknown sandbox profile: $SANDBOX_PROFILE" >&2
    exit 1
    ;;
esac

seed_agent_auth
seed_codex_builtin_skills

if [[ -S /run/host-control/forge-broker.sock ]]; then
  /usr/local/libexec/forge-relay > /tmp/sandbox-logs/forge-relay.log 2>&1 &
  forge_relay_pid=$!
fi

start_usbmuxd
dbus-daemon --session --address="$DBUS_SESSION_BUS_ADDRESS" --fork --nopidfile
start_sshd
start_tmux_resurrect_autosave

host_wl_socket=""
for candidate in /run/host-wayland/*; do
  if [[ -S "$candidate" ]]; then
    host_wl_socket="$candidate"
    break
  fi
done

if [[ -n "$host_wl_socket" ]]; then
  WAYLAND_DISPLAY="$host_wl_socket" WLR_BACKENDS=wayland,headless WLR_WL_OUTPUTS=0 \
    sway -d -c "$HOME/.config/sway/config" > /tmp/sandbox-logs/sway.log 2>&1 &
else
  sway -d -c "$HOME/.config/sway/config" > /tmp/sandbox-logs/sway.log 2>&1 &
fi
sway_pid=$!

for _ in $(seq 1 100); do
  if [[ -S "$SWAYSOCK" ]]; then
    break
  fi
  sleep 0.1
done

if [[ ! -S "$SWAYSOCK" ]]; then
  echo "sway failed to create its IPC socket" >&2
  tail -n 200 /tmp/sandbox-logs/sway.log >&2 || true
  exit 1
fi

# sway auto-picks its client socket name (wayland-0, wayland-1, ...); detect
# it rather than assuming, since the name shifts with the backend setup.
detected_display=""
for _ in $(seq 1 50); do
  detected_display="$(find "$XDG_RUNTIME_DIR" -maxdepth 1 -name 'wayland-*' ! -name '*.lock' -printf '%f\n' 2>/dev/null | head -n 1)"
  if [[ -n "$detected_display" ]]; then
    break
  fi
  sleep 0.1
done
export WAYLAND_DISPLAY="${detected_display:-$WAYLAND_DISPLAY}"
write_ssh_environment

/usr/local/bin/sandbox-view start

# The container lives as long as both core daemons do. When one dies, name it
# and surface its log on stderr -- that's what `sandbox logs` shows, and a
# sandbox that "just exited" with empty logs is undiagnosable from the host.
rc=0
wait -n ${sshd_pid:+$sshd_pid} "$sway_pid" || rc=$?
if [[ -n "${sshd_pid:-}" ]] && ! kill -0 "$sshd_pid" 2>/dev/null; then
  echo "sandbox: sshd exited with status $rc; last log lines:" >&2
  tail -n 20 /tmp/sandbox-logs/sshd.log >&2 || true
fi
if ! kill -0 "$sway_pid" 2>/dev/null; then
  echo "sandbox: sway exited with status $rc; last log lines:" >&2
  tail -n 20 /tmp/sandbox-logs/sway.log >&2 || true
fi
exit "$rc"
