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
export SANDBOX_DESKTOP_MANAGER_DIR="${SANDBOX_DESKTOP_MANAGER_DIR:-/opt/desktop-manager}"
export SANDBOX_WEB_LISTEN_PORT="${SANDBOX_WEB_LISTEN_PORT:-6080}"
export SANDBOX_VNC_LISTEN_PORT="${SANDBOX_VNC_LISTEN_PORT:-5900}"
export SANDBOX_SSH_LISTEN_PORT="${SANDBOX_SSH_LISTEN_PORT:-2222}"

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
  if [[ -n "${sshd_pid:-}" ]]; then
    kill "$sshd_pid" 2>/dev/null || true
  fi
  if [[ -n "${novnc_pid:-}" ]]; then
    kill "$novnc_pid" 2>/dev/null || true
  fi
  if [[ -n "${wayvnc_pid:-}" ]]; then
    kill "$wayvnc_pid" 2>/dev/null || true
  fi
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
}

seed_agent_auth() {
  # Seed Claude/Codex logins from the host (mounted read-only at
  # /run/host-auth) into the persistent, writable sandbox home. Copied once so
  # tokens can refresh in here without ever modifying the host's real
  # credentials. Delete a seeded file to re-pull it from the host next start.
  if [[ -d /run/host-auth/codex ]]; then
    mkdir -p "$HOME/.codex"
    [[ -f "$HOME/.codex/auth.json" ]] \
      || cp /run/host-auth/codex/auth.json "$HOME/.codex/auth.json" 2>/dev/null || true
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
        if [[ -f /run/host-auth/codex/config.toml ]]; then
          grep -vE '^[[:space:]]*(approval_policy|sandbox_mode)[[:space:]]*=' \
            /run/host-auth/codex/config.toml
        fi
      } > "$HOME/.codex/config.toml"
    fi
  fi

  if [[ -d /run/host-auth/claude ]]; then
    mkdir -p "$HOME/.claude"
    [[ -f "$HOME/.claude/.credentials.json" ]] \
      || cp /run/host-auth/claude/.credentials.json "$HOME/.claude/.credentials.json" 2>/dev/null || true
    chmod 600 "$HOME/.claude/.credentials.json" 2>/dev/null || true
  fi

  if [[ -f /run/host-auth/claude.json && ! -f "$HOME/.claude.json" ]]; then
    # Minimal identity (account + userID) so Claude recognizes the login and
    # skips onboarding, without dragging in the host's full project history.
    python3 - <<'PY' 2>/dev/null || cp /run/host-auth/claude.json "$HOME/.claude.json"
import json, os
d = json.load(open("/run/host-auth/claude.json"))
out = {k: d[k] for k in ("userID", "oauthAccount") if k in d}
out["hasCompletedOnboarding"] = True
json.dump(out, open(os.path.expanduser("~/.claude.json"), "w"))
PY
    chmod 600 "$HOME/.claude.json" 2>/dev/null || true
  fi
}

prepare_desktop_manager_profile() {
  if [[ ! -d "$SANDBOX_DESKTOP_MANAGER_DIR" ]]; then
    echo "desktop-manager repo not mounted at $SANDBOX_DESKTOP_MANAGER_DIR" >&2
    exit 1
  fi

  "$SANDBOX_DESKTOP_MANAGER_DIR/deploy.sh" > /tmp/sandbox-logs/deploy.log 2>&1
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
EOF
    [[ -n "${PIPEWIRE_REMOTE:-}" ]] && echo "PIPEWIRE_REMOTE=$PIPEWIRE_REMOTE"
    [[ -n "${PULSE_SERVER:-}" ]] && echo "PULSE_SERVER=$PULSE_SERVER"
  } > "$HOME/.ssh/environment"
  chmod 600 "$HOME/.ssh/environment"

  if [[ -f /run/sandbox-ssh/host_ed25519_key ]]; then
    install -m 600 /run/sandbox-ssh/host_ed25519_key /tmp/ssh-host-keys/ssh_host_ed25519_key
  fi
  if [[ -f /run/sandbox-ssh/host_ed25519_key.pub ]]; then
    install -m 644 /run/sandbox-ssh/host_ed25519_key.pub /tmp/ssh-host-keys/ssh_host_ed25519_key.pub
  fi
}

prepare_wine_support() {
  # --wine (SANDBOX_WINE=1). Wine lives under /usr, which is not part of the
  # persistent /home or /workspace volumes, so a fresh container reinstalls it
  # every boot; scripts/start mounts a shared pacman cache so that's a cache
  # hit, not a re-download. This installs Wine itself only -- app-specific
  # prerequisites (e.g. `winetricks vcrun2008` for an older MFC app) are on
  # whoever is using it, the same as installing anything else in the sandbox.
  if [[ "${SANDBOX_WINE:-0}" != 1 ]]; then
    return
  fi
  if command -v wine >/dev/null 2>&1; then
    return
  fi
  # shellcheck disable=SC2024 # redirect is by this (unprivileged) shell into
  # a dir we already own, not by sudo -- not the "sudo can't write there" case
  sudo pacman -Sy --needed --noconfirm wine wine-mono wine-gecko winetricks cabextract \
    > /tmp/sandbox-logs/wine-install.log 2>&1 \
    || echo "warning: --wine package install failed, see /tmp/sandbox-logs/wine-install.log" >&2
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

start_sshd() {
  if [[ ! -f /tmp/ssh-host-keys/ssh_host_ed25519_key ]]; then
    return
  fi
  /usr/bin/sshd -D \
    -f /etc/ssh/sshd_config \
    -o "Port=$SANDBOX_SSH_LISTEN_PORT" \
    -o "ListenAddress=0.0.0.0" \
    > /tmp/sandbox-logs/sshd.log 2>&1 &
  sshd_pid=$!
}

prepare_headless_overlay
prepare_audio_access
prepare_ssh_access
prepare_shell_profile
prepare_wine_support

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

dbus-daemon --session --address="$DBUS_SESSION_BUS_ADDRESS" --fork --nopidfile
start_sshd

sway -d -c "$HOME/.config/sway/config" > /tmp/sandbox-logs/sway.log 2>&1 &
sway_pid=$!

for _ in $(seq 1 100); do
  if [[ -S "$SWAYSOCK" && -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]]; then
    break
  fi
  sleep 0.1
done

if [[ ! -S "$SWAYSOCK" ]]; then
  echo "sway failed to create its IPC socket" >&2
  tail -n 200 /tmp/sandbox-logs/sway.log >&2 || true
  exit 1
fi

wayvnc --output=HEADLESS-1 --render-cursor 0.0.0.0 "$SANDBOX_VNC_LISTEN_PORT" \
  > /tmp/sandbox-logs/wayvnc.log 2>&1 &
wayvnc_pid=$!

/opt/noVNC/utils/novnc_proxy --listen "$SANDBOX_WEB_LISTEN_PORT" --vnc "127.0.0.1:$SANDBOX_VNC_LISTEN_PORT" \
  > /tmp/sandbox-logs/novnc.log 2>&1 &
novnc_pid=$!

wait -n ${sshd_pid:+$sshd_pid} "$sway_pid" "$wayvnc_pid" "$novnc_pid"
