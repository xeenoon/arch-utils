#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
WAYBAR_LOG="${RUNTIME_DIR}/waybar-build.log"
STATE_ROOT="${XDG_STATE_HOME:-$HOME/.local/state}/desktop-manager"
DATA_ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/desktop-manager"
INSTALL_ROOT="$DATA_ROOT/current"
BACKUP_ROOT="$STATE_ROOT/backups/$(date +%Y%m%d-%H%M%S)"
SESSION_RESTORE_FLAG="$STATE_ROOT/session-restore.enabled"
BOUNCING_HEADS_FLAG="$STATE_ROOT/bouncing-heads.enabled"
INSTALL_PACKAGES=0
SESSION_RESTORE=0
BOUNCING_HEADS=0
CHECK_ONLY=0
BACKUP_USED=0

usage() {
  cat <<'EOF'
usage: ./build.sh [--install-packages] [--session-restore] [--bouncing-heads]
                 [--check-only]

  --install-packages  Install packages from arch-packages.txt with pacman.
  --session-restore   Wire up the experimental Chromium/tmux/Sway session
                      restore stack. Without it the desktop uses plain foot
                      terminals and plain Chromium.
  --bouncing-heads    Build lockscreen/ and use the patched swaylock that
                      bounces the two heads around the locked screen. Without
                      it the packaged swaylock is used, and the locked-idle
                      blank drops back to 3s from the 20s the animation wants.
  --check-only        Validate source files without installing or restarting.
EOF
}

while (($#)); do
  case "$1" in
    --install-packages)
      INSTALL_PACKAGES=1
      ;;
    --session-restore)
      SESSION_RESTORE=1
      ;;
    --bouncing-heads)
      BOUNCING_HEADS=1
      ;;
    --check-only)
      CHECK_ONLY=1
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage >&2
      exit 1
      ;;
  esac
  shift
done

cd "$REPO_DIR"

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
  local output
  output="$("$REPO_DIR/popupctl" daemon status 2>&1)" || true
  [[ "$output" != *"usage:"* ]]
}

backup_target() {
  local target="$1"
  [[ -e "$target" || -L "$target" ]] || return 0

  local relative="${target#$HOME/}"
  local backup="$BACKUP_ROOT/$relative"
  mkdir -p "$(dirname "$backup")"
  cp -a "$target" "$backup"
  BACKUP_USED=1
}

install_plain() {
  local source="$1"
  local target="$2"
  local mode="$3"

  backup_target "$target"
  install -Dm"$mode" "$source" "$target"
}

# Reserve the last physical core for the desktop UI, and cap what the
# memory-hungry slices may take so the compositor always has room.
install_cpu_reserve_units() {
  local pool reserve total_mib budget term_high term_max app_high app_max
  local units="$HOME/.config/systemd/user"

  pool="$(python3 "$REPO_DIR/cpu_reserve.py" show | awk '/^pool/ {print $3}')"
  reserve="$(python3 "$REPO_DIR/cpu_reserve.py" show | awk '/^reserve/ {print $3}')"
  if [[ -z "$pool" || "$reserve" == "(none)" ]]; then
    echo "==> Skipping CPU reservation (no spare physical core on this machine)"
    return 0
  fi
  echo "==> Reserving CPUs $reserve for the desktop (pool: $pool)"

  total_mib=$(( $(awk '/^MemTotal:/ {print $2}' /proc/meminfo) / 1024 ))
  # Hold back a gigabyte for the UI plus a gigabyte of kernel/page-cache
  # slack; the rest is what the capped slices may share.
  budget=$(( total_mib - 1024 - 1024 ))
  if (( budget < 2048 )); then
    echo "==> Skipping memory caps (only ${total_mib}MiB total)"
    return 0
  fi
  term_max=$(( budget * 75 / 100 ))
  term_high=$(( term_max * 90 / 100 ))
  app_max=$(( budget * 25 / 100 ))
  app_high=$(( app_max * 90 / 100 ))

  render_cpu_reserve_unit() {
    local source="$1" target="$2"
    backup_target "$target"
    mkdir -p "$(dirname "$target")"
    sed -e "s/__POOL_CPUS__/${pool}/g" \
        -e "s/__TERM_MEM_HIGH__/${term_high}M/g" \
        -e "s/__TERM_MEM_MAX__/${term_max}M/g" \
        -e "s/__APP_MEM_HIGH__/${app_high}M/g" \
        -e "s/__APP_MEM_MAX__/${app_max}M/g" \
        "$source" > "$target"
    chmod 644 "$target"
  }

  render_cpu_reserve_unit "$REPO_DIR/config/systemd/user/term.slice" \
    "$units/term.slice"
  render_cpu_reserve_unit "$REPO_DIR/config/systemd/user/app.slice.d/10-cpu-reserve.conf" \
    "$units/app.slice.d/10-cpu-reserve.conf"

  echo "    terminals: max ${term_max}MiB   background services: max ${app_max}MiB"

  if systemctl --user is-system-running >/dev/null 2>&1 || \
     systemctl --user is-system-running 2>/dev/null | grep -q degraded; then
    systemctl --user daemon-reload || true
    if ! grep -qw cpuset /sys/fs/cgroup/user.slice/user-"$(id -u)".slice/cgroup.subtree_control 2>/dev/null; then
      echo "    note: cpuset is not delegated yet -- AllowedCPUs stays inert until"
      echo "          the system drop-in is installed (see README: reserved core)."
    fi
  fi
}

refresh_install_root() {
  mkdir -p "$DATA_ROOT"
  ln -sfn "$REPO_DIR" "$INSTALL_ROOT"
}

escape_sed_replacement() {
  local value="$1"
  value="${value//\\/\\\\}"
  value="${value//&/\\&}"
  value="${value//|/\\|}"
  printf '%s' "$value"
}

render_template() {
  local source="$1"
  local target="$2"
  local mode="$3"
  local tmp replacement

  tmp="$(mktemp)"
  replacement="$(escape_sed_replacement "$INSTALL_ROOT")"
  if ! awk -v enabled="$SESSION_RESTORE" '
    /#__SR_BEGIN__/ { in_block = 1; branch = "if";   next }
    /#__SR_ELSE__/  {                branch = "else"; next }
    /#__SR_END__/   { in_block = 0; branch = "";      next }
    {
      if (!in_block) { print; next }
      if (branch == "if"   && enabled == "1") print
      if (branch == "else" && enabled != "1") print
    }
  ' "$source" | sed "s|__REPO_DIR__|$replacement|g" > "$tmp"; then
    rm -f "$tmp"
    return 1
  fi
  backup_target "$target"
  install -Dm"$mode" "$tmp" "$target"
  rm -f "$tmp"
}

install_packages() {
  local packages=()
  local package
  while IFS= read -r package; do
    package="${package%%#*}"
    package="${package#"${package%%[![:space:]]*}"}"
    package="${package%"${package##*[![:space:]]}"}"
    [[ -n "$package" ]] || continue
    packages+=("$package")
  done < "$REPO_DIR/arch-packages.txt"

  if ((${#packages[@]} == 0)); then
    return 0
  fi

  if ! command -v pacman >/dev/null 2>&1; then
    echo "pacman is required for --install-packages" >&2
    exit 1
  fi

  sudo pacman -S --needed --noconfirm "${packages[@]}"
}

validate_sources() {
  echo "==> Validating Python"
  # Compile bytecode into a throwaway tree, not __pycache__/ next to the
  # sources: the sandbox mounts this repo read-only at /opt/desktop-manager,
  # where in-tree .pyc writes fail with EROFS and abort the whole build.
  local pycache_prefix
  pycache_prefix="$(mktemp -d)"
  if ((${#python_files[@]} > 0)); then
    PYTHONPYCACHEPREFIX="$pycache_prefix" python3 -m py_compile "${python_files[@]}"
  fi
  if [[ -d chromium_session ]]; then
    PYTHONPYCACHEPREFIX="$pycache_prefix" python3 -m compileall -q chromium_session
  fi
  if [[ -d proof ]]; then
    PYTHONPYCACHEPREFIX="$pycache_prefix" python3 -m compileall -q proof -x '(^|/)artifacts/'
  fi
  rm -rf "$pycache_prefix"

  echo "==> Validating shell wrappers"
  if ((${#shell_files[@]} > 0)); then
    bash -n "${shell_files[@]}"
  fi
  for wrapper in terminal-launch chromium_session/bin/*; do
    [[ -f "$wrapper" ]] || continue
    bash -n "$wrapper"
  done

  echo "==> Validating Chromium extension and repo configs"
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
  if [[ -f config/sway/config ]] && command -v sway >/dev/null 2>&1; then
    sway --validate --config config/sway/config >/dev/null 2>&1 || \
      echo "warning: repo sway validation skipped (headless or unsupported environment)" >&2
  fi
}

# The locked-idle blank only needs to wait while something is on screen worth
# looking at, so the timeout follows the animation toggle.
install_swayidle_lock() {
  local tmp timeout
  if ((BOUNCING_HEADS)); then
    timeout=20
  else
    timeout=3
  fi
  tmp="$(mktemp)"
  sed "s|__LOCK_IDLE_TIMEOUT__|$timeout|g" \
    "$REPO_DIR/config/local-bin/swayidle-lock" > "$tmp"
  backup_target "$HOME/.local/bin/swayidle-lock"
  install -Dm755 "$tmp" "$HOME/.local/bin/swayidle-lock"
  rm -f "$tmp"
}

# ~/.local/bin precedes /usr/bin on PATH, so dropping the patched binary there
# shadows the packaged swaylock for every bare `swaylock` call. Copy rather
# than symlink: a `ninja clean` must not be able to break the lock screen.
install_lockscreen() {
  local target="$HOME/.local/bin/swaylock"

  if ((! BOUNCING_HEADS)); then
    rm -f "$target"
    return 0
  fi

  echo "==> Building the bouncing-heads lock screen"
  if ! "$REPO_DIR/lockscreen/build.sh" >/dev/null; then
    # Never leave the session without a working locker.
    rm -f "$target"
    echo "warning: lockscreen build failed; keeping the packaged swaylock" >&2
    return 0
  fi
  install -Dm755 "$REPO_DIR/lockscreen/swaylock/build/swaylock" "$target"
}

install_desktop() {
  if ((INSTALL_PACKAGES)); then
    install_packages
  fi

  refresh_install_root

  mkdir -p "$STATE_ROOT"
  if ((SESSION_RESTORE)); then
    : > "$SESSION_RESTORE_FLAG"
  else
    rm -f "$SESSION_RESTORE_FLAG"
  fi

  if ((BOUNCING_HEADS)); then
    : > "$BOUNCING_HEADS_FLAG"
  else
    rm -f "$BOUNCING_HEADS_FLAG"
  fi

  render_template "$REPO_DIR/config/sway/config" "$HOME/.config/sway/config" 644
  install_plain "$REPO_DIR/config/sway/scripts/waybar-reveal.sh" "$HOME/.config/sway/scripts/waybar-reveal.sh" 755
  install_plain "$REPO_DIR/config/sway/scripts/sandbox-bindings.sh" "$HOME/.config/sway/scripts/sandbox-bindings.sh" 755
  install_plain "$REPO_DIR/config/sway/scripts/start-ytmcli.sh" "$HOME/.config/sway/scripts/start-ytmcli.sh" 755
  install_plain "$REPO_DIR/config/sway/scripts/focus-ytmcli.sh" "$HOME/.config/sway/scripts/focus-ytmcli.sh" 755
  install_plain "$REPO_DIR/config/sway/scripts/ytmcli-window-id.sh" "$HOME/.config/sway/scripts/ytmcli-window-id.sh" 755
  install_plain "$REPO_DIR/config/sway/scripts/launch-ytmcli.sh" "$HOME/.config/sway/scripts/launch-ytmcli.sh" 755

  render_template "$REPO_DIR/config/waybar/config" "$HOME/.config/waybar/config" 644
  install_plain "$REPO_DIR/config/waybar/style.css" "$HOME/.config/waybar/style.css" 644
  install_plain "$REPO_DIR/config/waybar/ytmcli.ico" "$HOME/.config/waybar/ytmcli.ico" 644
  install_plain "$REPO_DIR/config/waybar/popup-active.css" "$HOME/.config/waybar/popup-active.css" 644
  install_plain "$REPO_DIR/config/waybar/window-name-overrides.json" "$HOME/.config/waybar/window-name-overrides.json" 644

  install_plain "$REPO_DIR/config/dunst/dunstrc" "$HOME/.config/dunst/dunstrc" 644
  render_template "$REPO_DIR/config/swaylock/config" "$HOME/.config/swaylock/config" 644
  install_plain "$REPO_DIR/config/wofi/config" "$HOME/.config/wofi/config" 644
  install_plain "$REPO_DIR/config/wofi/style.css" "$HOME/.config/wofi/style.css" 644
  install_plain "$REPO_DIR/config/foot/foot.ini" "$HOME/.config/foot/foot.ini" 644
  render_template "$REPO_DIR/config/tmux/tmux.conf" "$HOME/.tmux.conf" 644
  install_plain "$REPO_DIR/config/apps/battery-saver.json" "$HOME/.config/battery-saver.json" 644
  install_plain "$REPO_DIR/config/apps/keepass-popup.json" "$HOME/.config/keepass-popup.json" 644
  install_swayidle_lock
  install_plain "$REPO_DIR/assets/wallpapers/catppuccin_wallpaper_1.png" "$HOME/.img/wallpapers/catppuccin_wallpaper_1.png" 644

  if [[ ! -e "$HOME/.local/share/keepass/dummy.kdbx" ]]; then
    install -Dm600 "$REPO_DIR/assets/keepass/dummy.kdbx" "$HOME/.local/share/keepass/dummy.kdbx"
  fi

  install_cpu_reserve_units

  install_lockscreen

  if ((SESSION_RESTORE)); then
    "$REPO_DIR/chromium_session/bin/install" --browser chromium >/dev/null
  fi

  if command -v sway >/dev/null 2>&1; then
    sway --validate --config "$HOME/.config/sway/config" >/dev/null 2>&1 || \
      echo "warning: installed sway validation skipped (headless or unsupported environment)" >&2
  fi
  python3 -m json.tool "$HOME/.config/waybar/config" >/dev/null
}

restart_live_desktop() {
  echo "==> Stopping popup processes from this checkout"
  if [[ -f "$REPO_DIR/popupctl" ]] && popupctl_daemon_supported; then
    "$REPO_DIR/popupctl" daemon stop || true
  fi
  # A previous deploy can leave a daemon alive after its pid file has been
  # replaced. Two host daemons would then read the same FIFO, making each
  # popup command land on one of them unpredictably. Match only our host
  # checkout/install paths: sandbox daemons live under their own home paths
  # and must remain untouched.
  for popupd_path in "$REPO_DIR/popupd.py" "$INSTALL_ROOT/popupd.py"; do
    [[ -f "$popupd_path" ]] && kill_processes_for_arg "$popupd_path" TERM
  done
  for file in wifi_popup.py bluetooth_popup.py usb_popup.py volume_popup.py brightness_popup.py launcher_popup.py keepass_popup.py battery_popup.py power_popup.py sandbox_popup.py; do
    if [[ -f "$REPO_DIR/$file" ]]; then
      kill_processes_for_arg "$REPO_DIR/$file" TERM
    fi
  done
  sleep 0.15
  for popupd_path in "$REPO_DIR/popupd.py" "$INSTALL_ROOT/popupd.py"; do
    [[ -f "$popupd_path" ]] && kill_processes_for_arg "$popupd_path" KILL
  done
  for file in wifi_popup.py bluetooth_popup.py usb_popup.py volume_popup.py brightness_popup.py launcher_popup.py keepass_popup.py battery_popup.py power_popup.py sandbox_popup.py; do
    if [[ -f "$REPO_DIR/$file" ]]; then
      kill_processes_for_arg "$REPO_DIR/$file" KILL
    fi
  done

  rm -f \
    "$RUNTIME_DIR"/wifi-popup.pid \
    "$RUNTIME_DIR"/bluetooth-popup.pid \
    "$RUNTIME_DIR"/volume-popup.pid \
    "$RUNTIME_DIR"/launcher-popup.pid \
    "$RUNTIME_DIR"/launcher-popup-daemon.pid \
    "$RUNTIME_DIR"/popupd.pid \
    "$RUNTIME_DIR"/waybar-popup-active

  echo "==> Reloading waybar"
  # A healthy bar is always a child of the sway that spawned it. A waybar whose
  # parent is init (PID 1) is a leftover from an earlier reload; left running it
  # overlaps the live bar on the same output and doubles the tray icons. Reap
  # those (and wait for them to exit) so a redeploy self-heals a duplicated bar.
  if pkill --parent 1 -x waybar 2>/dev/null; then
    for _ in $(seq 1 20); do
      pgrep --parent 1 -x waybar >/dev/null 2>&1 || break
      sleep 0.05
    done
  fi
  if pgrep -x waybar >/dev/null 2>&1; then
    # A sway-tracked bar is live: reload it in place to pick up the new config.
    pkill -USR2 -x waybar 2>/dev/null || true
  elif swaymsg -t get_version >/dev/null 2>&1; then
    # No bar left running: ask sway to respawn its bar { } blocks as tracked
    # children. `swaymsg reload` restarts both mainbar and bottombar. (The old
    # `swaymsg bar mainbar swaybar_command waybar` here was rejected by sway at
    # runtime -- "Can only be used in the config file" -- so it silently did
    # nothing, and it only ever named mainbar, never bottombar.)
    swaymsg reload >/dev/null 2>&1 || true
  fi
  sleep 0.3

  echo "==> Restarting popup daemon"
  if [[ -f "$REPO_DIR/popupctl" ]] && popupctl_daemon_supported; then
    local popupctl_command
    printf -v popupctl_command '%q' "$REPO_DIR/popupctl"
    if [[ -n "${SWAYSOCK:-}" ]] && swaymsg \
      "exec --no-startup-id $popupctl_command daemon start" >/dev/null 2>&1; then
      for _ in {1..100}; do
        "$REPO_DIR/popupctl" daemon status >/dev/null 2>&1 && break
        sleep 0.05
      done
    fi
    "$REPO_DIR/popupctl" daemon status >/dev/null 2>&1 || \
      "$REPO_DIR/popupctl" daemon start || true
  elif [[ -f "$REPO_DIR/popupctl" ]]; then
    "$REPO_DIR/popupctl" warm || true
  fi
}

validate_sources

if ((CHECK_ONLY)); then
  echo "Check complete"
  exit 0
fi

echo "==> Installing desktop-manager"
install_desktop
restart_live_desktop

if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "Build complete for $(git rev-parse --short HEAD)"
else
  echo "Build complete"
fi
echo "Stable install root: $INSTALL_ROOT"
if ((BACKUP_USED)); then
  echo "Backups: $BACKUP_ROOT"
else
  echo "Backups: none needed"
fi
if ((SESSION_RESTORE)); then
  echo "Session restore: ENABLED (experimental)"
else
  echo "Session restore: disabled"
fi
if ((BOUNCING_HEADS)); then
  echo "Bouncing heads: ENABLED (patched swaylock in ~/.local/bin)"
else
  echo "Bouncing heads: disabled (packaged swaylock)"
fi
echo "Waybar log: $WAYBAR_LOG"
