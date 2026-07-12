#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
STATE_ROOT="${XDG_STATE_HOME:-$HOME/.local/state}/desktop-manager"
BACKUP_ROOT="$STATE_ROOT/backups/$(date +%Y%m%d-%H%M%S)"
INSTALL_PACKAGES=0

usage() {
  cat <<'EOF'
usage: ./deploy.sh [--install-packages]
EOF
}

while (($#)); do
  case "$1" in
    --install-packages)
      INSTALL_PACKAGES=1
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

render_template() {
  local source="$1"
  local target="$2"
  local mode="$3"
  local tmp

  tmp="$(mktemp)"
  sed "s|__REPO_DIR__|$REPO_DIR|g" "$source" > "$tmp"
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

  sudo pacman -S --needed "${packages[@]}"
}

if ((INSTALL_PACKAGES)); then
  install_packages
fi

render_template "$REPO_DIR/config/sway/config" "$HOME/.config/sway/config" 644
install_plain "$REPO_DIR/config/sway/scripts/waybar-reveal.sh" "$HOME/.config/sway/scripts/waybar-reveal.sh" 755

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

"$REPO_DIR/chromium_session/bin/install" --browser chromium >/dev/null

if command -v sway >/dev/null 2>&1; then
  sway --validate --config "$HOME/.config/sway/config" >/dev/null 2>&1 || \
    echo "warning: sway validation skipped (headless or unsupported environment)" >&2
fi

if command -v python3 >/dev/null 2>&1; then
  python3 -m json.tool "$HOME/.config/waybar/config" >/dev/null
fi

echo "Installed desktop-manager from $REPO_DIR"
echo "Backups: $BACKUP_ROOT"
