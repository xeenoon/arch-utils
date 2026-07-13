#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
STATE_ROOT="${XDG_STATE_HOME:-$HOME/.local/state}/desktop-manager"
DATA_ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/desktop-manager"
INSTALL_ROOT="$DATA_ROOT/current"
BACKUP_ROOT="$STATE_ROOT/backups/$(date +%Y%m%d-%H%M%S)"
# Sentinel that tells the always-running popups/launcher whether the
# experimental session-restore stack was opted into at deploy time.
SESSION_RESTORE_FLAG="$STATE_ROOT/session-restore.enabled"
INSTALL_PACKAGES=0
SESSION_RESTORE=0

usage() {
  cat <<'EOF'
usage: ./deploy.sh [--install-packages] [--session-restore]

  --session-restore   Wire up the experimental Chromium/tmux/Sway session
                      restore stack (opt-in, for development only). Without it
                      the desktop uses plain foot terminals and plain Chromium,
                      nothing is relaunched at Sway start, and the power menu's
                      reconstruct/hibernate actions are still shown but error
                      out instead of running.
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

backup_target() {
  local target="$1"
  [[ -e "$target" || -L "$target" ]] || return 0

  local relative="${target#$HOME/}"
  local backup="$BACKUP_ROOT/$relative"
  mkdir -p "$(dirname "$backup")"
  cp -a "$target" "$backup"
}

install_plain() {
  local source="$1"
  local target="$2"
  local mode="$3"

  backup_target "$target"
  install -Dm"$mode" "$source" "$target"
}

refresh_install_root() {
  mkdir -p "$DATA_ROOT"
  ln -sfn "$REPO_DIR" "$INSTALL_ROOT"
}

render_template() {
  local source="$1"
  local target="$2"
  local mode="$3"
  local tmp

  # Two-pass render:
  #   1. Resolve #__SR_BEGIN__/#__SR_ELSE__/#__SR_END__ conditional blocks
  #      against $SESSION_RESTORE. The "if" branch is kept only when session
  #      restore is enabled; the optional "else" branch is kept otherwise. A
  #      block with no else simply vanishes when disabled. Marker lines are
  #      always stripped.
  #   2. Substitute the stable install path.
  tmp="$(mktemp)"
  awk -v enabled="$SESSION_RESTORE" '
    /#__SR_BEGIN__/ { in_block = 1; branch = "if";   next }
    /#__SR_ELSE__/  {                branch = "else"; next }
    /#__SR_END__/   { in_block = 0; branch = "";      next }
    {
      if (!in_block) { print; next }
      if (branch == "if"   && enabled == "1") print
      if (branch == "else" && enabled != "1") print
    }
  ' "$source" | sed "s|__REPO_DIR__|$INSTALL_ROOT|g" > "$tmp"
  backup_target "$target"
  install -Dm"$mode" "$tmp" "$target"
  rm -f "$tmp"
}

install_packages() {
  local packages=()
  while IFS= read -r package; do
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

if ((INSTALL_PACKAGES)); then
  install_packages
fi

refresh_install_root

# Record the opt-in so the resident popups/launcher (which run straight from the
# repo via the install symlink) can tell whether the session-restore stack was
# wired up on this deploy.
mkdir -p "$STATE_ROOT"
if ((SESSION_RESTORE)); then
  : > "$SESSION_RESTORE_FLAG"
else
  rm -f "$SESSION_RESTORE_FLAG"
fi

render_template "$REPO_DIR/config/sway/config" "$HOME/.config/sway/config" 644
install_plain "$REPO_DIR/config/sway/scripts/waybar-reveal.sh" "$HOME/.config/sway/scripts/waybar-reveal.sh" 755
install_plain "$REPO_DIR/config/sway/scripts/sandbox-bindings.sh" "$HOME/.config/sway/scripts/sandbox-bindings.sh" 755

render_template "$REPO_DIR/config/waybar/config" "$HOME/.config/waybar/config" 644
install_plain "$REPO_DIR/config/waybar/style.css" "$HOME/.config/waybar/style.css" 644
install_plain "$REPO_DIR/config/waybar/popup-active.css" "$HOME/.config/waybar/popup-active.css" 644
install_plain "$REPO_DIR/config/waybar/window-name-overrides.json" "$HOME/.config/waybar/window-name-overrides.json" 644

install_plain "$REPO_DIR/config/dunst/dunstrc" "$HOME/.config/dunst/dunstrc" 644
install_plain "$REPO_DIR/config/swaylock/config" "$HOME/.config/swaylock/config" 644
install_plain "$REPO_DIR/config/wofi/config" "$HOME/.config/wofi/config" 644
install_plain "$REPO_DIR/config/wofi/style.css" "$HOME/.config/wofi/style.css" 644
install_plain "$REPO_DIR/config/foot/foot.ini" "$HOME/.config/foot/foot.ini" 644
render_template "$REPO_DIR/config/tmux/tmux.conf" "$HOME/.tmux.conf" 644
install_plain "$REPO_DIR/config/apps/battery-saver.json" "$HOME/.config/battery-saver.json" 644
install_plain "$REPO_DIR/config/apps/keepass-popup.json" "$HOME/.config/keepass-popup.json" 644
install_plain "$REPO_DIR/config/local-bin/swayidle-lock" "$HOME/.local/bin/swayidle-lock" 755
install_plain "$REPO_DIR/assets/wallpapers/catppuccin_wallpaper_1.png" "$HOME/.img/wallpapers/catppuccin_wallpaper_1.png" 644
# Demo vault only — never overwrite a real database the user has pointed
# keepass-popup.json at. Master password: demo1234 (see README).
if [[ ! -e "$HOME/.local/share/keepass/dummy.kdbx" ]]; then
  install -Dm600 "$REPO_DIR/assets/keepass/dummy.kdbx" "$HOME/.local/share/keepass/dummy.kdbx"
fi

if ((SESSION_RESTORE)); then
  "$REPO_DIR/chromium_session/bin/install" --browser chromium >/dev/null
fi

if command -v sway >/dev/null 2>&1; then
  sway --validate --config "$HOME/.config/sway/config" >/dev/null 2>&1 || \
    echo "warning: sway validation skipped (headless or unsupported environment)" >&2
fi

if command -v python3 >/dev/null 2>&1; then
  python3 -m json.tool "$HOME/.config/waybar/config" >/dev/null
fi

echo "Installed desktop-manager from $REPO_DIR"
echo "Stable install root: $INSTALL_ROOT"
echo "Backups: $BACKUP_ROOT"
if ((SESSION_RESTORE)); then
  echo "Session restore: ENABLED (experimental) — pass no flag to deploy a clean desktop"
else
  echo "Session restore: disabled — plain foot/chromium; power menu restore actions error out"
fi
