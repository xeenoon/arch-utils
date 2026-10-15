#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE_NAME="${IMAGE_NAME:-localhost/codex-sway-sandbox:latest}"
# Built by `./scripts/build --wine`: same image with Wine baked in at build
# time, selected at boot by `./sandbox --wine` (see wine_enabled() below).
WINE_IMAGE_NAME="${WINE_IMAGE_NAME:-${IMAGE_NAME%:*}:wine}"
# Built by `./scripts/build --android`: same image with Google's Android SDK
# and emulator baked in, selected at boot by `./sandbox --android`.
ANDROID_IMAGE_NAME="${ANDROID_IMAGE_NAME:-${IMAGE_NAME%:*}:android}"
# Built by `./scripts/build --ios`: same image with the iOS SDK and signing
# tools baked in, selected at boot by `./sandbox --ios`.
IOS_IMAGE_NAME="${IOS_IMAGE_NAME:-${IMAGE_NAME%:*}:ios}"
HOST_HOME="${HOST_HOME:-$HOME}"
# These projects are siblings both in the arch-utils monorepo and in the
# original standalone checkout layout.
DESKTOP_MANAGER_DIR="${DESKTOP_MANAGER_DIR:-$ROOT_DIR/../desktop-manager}"
# The secret file stays local and ignored; only the git-server tooling is
# versioned alongside the sandbox.
GIT_SERVER_SECRETS="${GIT_SERVER_SECRETS:-$ROOT_DIR/../git-server/.secrets}"
FORGE_HOST_URL="${FORGE_HOST_URL:-http://localhost:3000}"                       # reachable from the host
FORGE_CONTAINER_URL="${FORGE_CONTAINER_URL:-http://127.0.0.1:31337}"            # per-instance broker inside the sandbox
FORGE_OWNER="${FORGE_OWNER:-xeenoon}"
SECURITY_VERSION=2
GENERATED_DIR="$ROOT_DIR/generated"
HOST_EXPLICIT_PACKAGES_FILE="$GENERATED_DIR/host-explicit-packages.txt"
DESKTOP_MANAGER_PACKAGES_FILE="$GENERATED_DIR/desktop-manager-packages.txt"
DESKTOP_MANAGER_EXPORT_DIR="$GENERATED_DIR/desktop-manager"
FOREIGN_PACKAGES_DIR="$GENERATED_DIR/foreign-packages"
PROJECT_PKG_CACHE="${PROJECT_PKG_CACHE:-$ROOT_DIR/.local/pacman/pkg}"
PODMAN_ROOT="${PODMAN_ROOT:-$ROOT_DIR/.local/podman/root}"
PODMAN_RUNROOT="${PODMAN_RUNROOT:-$ROOT_DIR/.local/podman/runroot}"
PODMAN_XDG_RUNTIME_DIR="${PODMAN_XDG_RUNTIME_DIR:-$ROOT_DIR/.local/podman/xdg-runtime}"
PODMAN_BOOT_ID_FILE="$PODMAN_XDG_RUNTIME_DIR/boot-id"
PACKAGE_SKIP=(
  amd-ucode
  efibootmgr
  linux
  linux-firmware
  poweralertd
  steam
  zram-generator
)

current_boot_id="$(cat /proc/sys/kernel/random/boot_id 2>/dev/null || true)"
recorded_boot_id="$(cat "$PODMAN_BOOT_ID_FILE" 2>/dev/null || true)"
if [[ -n "$recorded_boot_id" && -n "$current_boot_id" \
    && "$recorded_boot_id" != "$current_boot_id" ]]; then
  rm -rf "$PODMAN_RUNROOT" "$PODMAN_XDG_RUNTIME_DIR"
fi
mkdir -p "$PODMAN_ROOT" "$PODMAN_RUNROOT" "$PODMAN_XDG_RUNTIME_DIR"
chmod 700 "$PODMAN_XDG_RUNTIME_DIR"
if [[ -n "$current_boot_id" ]]; then
  printf '%s\n' "$current_boot_id" > "$PODMAN_BOOT_ID_FILE"
  chmod 600 "$PODMAN_BOOT_ID_FILE"
fi

podman_cmd() {
  env XDG_RUNTIME_DIR="$PODMAN_XDG_RUNTIME_DIR" \
    podman \
    --root "$PODMAN_ROOT" \
    --runroot "$PODMAN_RUNROOT" \
    "$@"
}

# Reclaim only disposable image/build cache after an instance has been
# removed. `image prune` never removes containers or images referenced by a
# container, so other running (or stopped) sandboxes remain untouched. Keep
# this deliberately narrower than `system prune`: the latter can remove
# stopped containers, networks, and volumes belonging to another instance.
prune_unused_podman_cache() {
  local output

  if ! output="$(podman_cmd image prune --force --build-cache 2>&1)"; then
    printf 'warning: failed to prune unused Podman image cache: %s\n' \
      "${output:-podman image prune failed}" >&2
    return 1
  fi
}

# Stored container state ("running", "exited", "paused", "created", "dead", ...)
# or empty when no such container exists.
container_status() {
  local container_name="$1"
  podman_cmd inspect -f '{{.State.Status}}' "$container_name" 2>/dev/null || true
}

# True only when the container is genuinely alive, verified by a probe rather
# than by trusting the stored state. An unclean host shutdown can leave a
# container marked "running" in podman's database while its process is gone;
# such a container fails the exec probe and must be recreated, not reused.
# `timeout` guards against a wedged podman/runtime hanging the launcher.
container_responsive() {
  local container_name="$1"
  local probe_timeout="${2:-15}"
  [[ "$(container_status "$container_name")" == "running" ]] || return 1
  timeout "$probe_timeout" env XDG_RUNTIME_DIR="$PODMAN_XDG_RUNTIME_DIR" \
    podman --root "$PODMAN_ROOT" --runroot "$PODMAN_RUNROOT" \
    exec "$container_name" true >/dev/null 2>&1
}

sandbox_network_mode() {
  # Podman 6 removed slirp4netns. pasta's --no-map-gw is the equivalent
  # isolation control: the namespace gateway is not translated back to the
  # host, so services bound to host loopback remain unreachable.
  printf '%s\n' 'pasta:--no-map-gw'
}

# Opt-in host device passthrough. Unlike networking, none of these are needed
# for the core agent workflow, and bluetooth in particular grants access to
# the whole host system D-Bus (not just bluez), so these default off.
truthy() {
  case "${1:-}" in
    1|true|True|TRUE|yes|Yes|YES|on|On|ON)
      return 0
      ;;
  esac
  return 1
}

audio_enabled() {
  truthy "${SANDBOX_AUDIO:-}"
}

battery_enabled() {
  truthy "${SANDBOX_BATTERY:-}"
}

wine_enabled() {
  truthy "${SANDBOX_WINE:-}"
}

android_enabled() {
  truthy "${SANDBOX_ANDROID:-}"
}

ios_enabled() {
  truthy "${SANDBOX_IOS:-}"
}

validate_image_variant_selection() {
  local enabled=0
  wine_enabled && ((enabled += 1))
  android_enabled && ((enabled += 1))
  ios_enabled && ((enabled += 1))
  if ((enabled > 1)); then
    echo "error: --wine, --android, and --ios are mutually exclusive" >&2
    return 2
  fi
}

selected_image_variant() {
  validate_image_variant_selection || return
  if android_enabled; then
    printf '%s\n' android
  elif wine_enabled; then
    printf '%s\n' wine
  elif ios_enabled; then
    printf '%s\n' ios
  else
    printf '%s\n' baseline
  fi
}

selected_image_name() {
  case "$(selected_image_variant)" in
    android) printf '%s\n' "$ANDROID_IMAGE_NAME" ;;
    wine) printf '%s\n' "$WINE_IMAGE_NAME" ;;
    ios) printf '%s\n' "$IOS_IMAGE_NAME" ;;
    baseline) printf '%s\n' "$IMAGE_NAME" ;;
  esac
}

container_forge_url() {
  printf '%s\n' "$FORGE_CONTAINER_URL"
}

container_name() {
  local instance_name="${1:-default}"
  printf 'sandbox-%s' "$instance_name"
}

instance_dir() {
  local instance_name="${1:-default}"
  validate_instance_name "$instance_name" >/dev/null
  printf '%s/instances/%s' "$ROOT_DIR" "$instance_name"
}

validate_instance_name() {
  "$ROOT_DIR/scripts/instance-state" validate-name "$1"
}

instance_meta_dir() {
  local instance_name="${1:-default}"
  printf '%s/meta' "$(instance_dir "$instance_name")"
}

# Force an instance's leftover container back to a clean slate so it can be
# recreated from the persistent instance dir. Copes with the debris of an
# unclean shutdown: a paused container that would block removal, and state so
# wedged that the first force-remove is refused (a `container cleanup` +
# second removal clears it). Also stops any clipboard bridge and drops its
# stale pid file so the recovered instance starts a fresh one. Best-effort --
# `podman run --replace` is the final backstop if a leftover still lingers.
reset_stale_container() {
  local container_name="$1"
  local instance_name="${2:-}"

  podman_cmd unpause "$container_name" >/dev/null 2>&1 || true
  podman_cmd rm -f "$container_name" >/dev/null 2>&1 || true
  if [[ -n "$(container_status "$container_name")" ]]; then
    podman_cmd container cleanup "$container_name" >/dev/null 2>&1 || true
    podman_cmd rm -f "$container_name" >/dev/null 2>&1 || true
  fi

  if [[ -n "$instance_name" ]]; then
    "$ROOT_DIR/scripts/clipboard" stop "$instance_name" >/dev/null 2>&1 || true
    "$ROOT_DIR/scripts/view" stop "$instance_name" >/dev/null 2>&1 || true
    "$ROOT_DIR/scripts/host-broker" stop "$instance_name" >/dev/null 2>&1 || true
    # The native attach watcher normally clears these when its window or the
    # container goes away. An unsafe crash can leave the files behind, making
    # `sandbox attach status` report an old monitor attachment after recovery.
    rm -f "$(instance_meta_dir "$instance_name")/attach.state" \
          "$(instance_meta_dir "$instance_name")/attach-watch.pid"
    rm -f "$(instance_meta_dir "$instance_name")/clipboard-sync.pid"
  fi
}

instance_env_path() {
  local instance_name="${1:-default}"
  printf '%s/instance.json' "$(instance_meta_dir "$instance_name")"
}

ensure_generated_dirs() {
  mkdir -p "$GENERATED_DIR" "$FOREIGN_PACKAGES_DIR" "$ROOT_DIR/instances" "$PROJECT_PKG_CACHE"
}

prepare_build_package_cache() {
  local host_pkg_cache

  ensure_generated_dirs
  host_pkg_cache="${HOST_PKG_CACHE:-/var/cache/pacman/pkg}"
  if [[ ! -d "$host_pkg_cache" ]]; then
    chmod 1777 "$PROJECT_PKG_CACHE"
    podman_cmd unshare find "$PROJECT_PKG_CACHE" -mindepth 1 -maxdepth 1 \
      -type d -name 'download-*' -exec rm -rf {} +
    return
  fi

  # Seed the project-local cache with any host package tarballs we can read.
  # Packages downloaded during `podman build` will also persist here for later runs.
  find "$host_pkg_cache" -maxdepth 1 -type f -readable \
    \( -name '*.pkg.tar.*' -o -name '*.db' -o -name '*.db.sig' -o -name '*.files' -o -name '*.files.sig' \) \
    -exec cp -n -t "$PROJECT_PKG_CACHE" {} +

  # Rootless bind mounts can write as a remapped UID instead of the host user.
  # Keep the cache directory sticky+writable and package files world-readable so
  # pacman can both reuse and extend this cache across builds.
  chmod 1777 "$PROJECT_PKG_CACHE"
  podman_cmd unshare find "$PROJECT_PKG_CACHE" -mindepth 1 -maxdepth 1 \
    -type d -name 'download-*' -exec rm -rf {} +
  find "$PROJECT_PKG_CACHE" -mindepth 1 -maxdepth 1 -type d -exec chmod 1777 {} + 2>/dev/null || true
  find "$PROJECT_PKG_CACHE" -maxdepth 1 -type f \
    \( -name '*.pkg.tar.*' -o -name '*.db' -o -name '*.db.sig' -o -name '*.files' -o -name '*.files.sig' \) \
    -exec chmod 0644 {} +
  find "$PROJECT_PKG_CACHE" -mindepth 1 -maxdepth 1 -type d -name 'download-*' -exec rm -rf {} +
}

sync_build_context() {
  local package
  local filtered_file
  local local_packages

  ensure_generated_dirs
  filtered_file="$HOST_EXPLICIT_PACKAGES_FILE.tmp"
  : > "$filtered_file"

  while IFS= read -r package; do
    [[ -n "$package" ]] || continue
    if printf '%s\n' "${PACKAGE_SKIP[@]}" | grep -Fxq "$package"; then
      continue
    fi
    printf '%s\n' "$package" >> "$filtered_file"
  done < <(pacman -Qqen)

  sort -u "$filtered_file" > "$HOST_EXPLICIT_PACKAGES_FILE"
  rm -f "$filtered_file"
  grep -vxF 'poweralertd' "$DESKTOP_MANAGER_DIR/arch-packages.txt" > "$DESKTOP_MANAGER_PACKAGES_FILE"

  # Export the current contents of tracked files only. The live worktree can
  # contain ignored credentials (notably .env), histories and editor state and
  # must never be mounted or sent into the image wholesale.
  rm -rf "$DESKTOP_MANAGER_EXPORT_DIR"
  mkdir -p "$DESKTOP_MANAGER_EXPORT_DIR"
  git -C "$DESKTOP_MANAGER_DIR" ls-files -z \
    | tar -C "$DESKTOP_MANAGER_DIR" --null -T - -cf - \
    | tar -C "$DESKTOP_MANAGER_EXPORT_DIR" -xf -

  rm -f "$FOREIGN_PACKAGES_DIR"/*.pkg.tar.zst
  local_packages=(
    "$HOST_HOME/repos/vendor/jlink/jlink-software-and-documentation-65:9.40-1-x86_64.pkg.tar.zst"
    "$HOST_HOME/repos/vendor/libudev0-shim/libudev0-shim-2-2-x86_64.pkg.tar.zst"
    "$HOST_HOME/programs/poweralertd/poweralertd-0.3.0-1-x86_64.pkg.tar.zst"
  )
  for package in "${local_packages[@]}"; do
    if [[ -f "$package" ]]; then
      cp -f "$package" "$FOREIGN_PACKAGES_DIR/"
    fi
  done
}

ensure_instance_layout() {
  local instance_name="${1:-default}"
  local base_dir
  base_dir="$(instance_dir "$instance_name")"
  mkdir -p "$base_dir/home" "$base_dir/workspace" "$base_dir/meta" "$base_dir/ssh" \
    "$base_dir/meta/seed-auth" "$base_dir/meta/control"
  chmod 700 "$base_dir" "$base_dir/meta" "$base_dir/ssh" \
    "$base_dir/meta/seed-auth" "$base_dir/meta/control"
}

prepare_instance_auth_seed() {
  local instance_name="${1:-default}"
  local seed_dir
  local name email
  seed_dir="$(instance_meta_dir "$instance_name")/seed-auth"
  mkdir -p "$seed_dir"
  chmod 700 "$seed_dir"
  rm -f "$seed_dir/auth.json" "$seed_dir/claude-credentials.json" \
    "$seed_dir/claude-identity.json" "$seed_dir/gitconfig"

  if [[ -f "$HOST_HOME/.codex/auth.json" ]]; then
    install -m 600 "$HOST_HOME/.codex/auth.json" "$seed_dir/auth.json"
  fi
  if [[ -f "$HOST_HOME/.claude/.credentials.json" ]]; then
    install -m 600 "$HOST_HOME/.claude/.credentials.json" "$seed_dir/claude-credentials.json"
  fi
  if [[ -f "$HOST_HOME/.claude.json" ]]; then
    python3 - "$HOST_HOME/.claude.json" "$seed_dir/claude-identity.json" <<'PY'
import json
import os
import sys

with open(sys.argv[1], encoding="utf-8") as stream:
    source = json.load(stream)
identity = {key: source[key] for key in ("userID", "oauthAccount") if key in source}
identity["hasCompletedOnboarding"] = True
temporary = sys.argv[2] + ".tmp"
with open(temporary, "w", encoding="utf-8") as stream:
    json.dump(identity, stream)
    stream.write("\n")
os.chmod(temporary, 0o600)
os.replace(temporary, sys.argv[2])
PY
  fi

  name="$(git config --global --get user.name 2>/dev/null || true)"
  email="$(git config --global --get user.email 2>/dev/null || true)"
  if [[ -n "$name" || -n "$email" ]]; then
    : > "$seed_dir/gitconfig"
    [[ -n "$name" ]] && git config --file "$seed_dir/gitconfig" user.name "$name"
    [[ -n "$email" ]] && git config --file "$seed_dir/gitconfig" user.email "$email"
    chmod 600 "$seed_dir/gitconfig"
  fi
}

scrub_instance_remote_credentials() {
  local instance_name="${1:-default}"
  local workspace config repo remote url sanitized
  workspace="$(instance_dir "$instance_name")/workspace"
  [[ -d "$workspace" ]] || return 0
  while IFS= read -r -d '' config; do
    repo="${config%/.git/config}"
    while IFS= read -r remote; do
      [[ -n "$remote" ]] || continue
      url="$(git -C "$repo" remote get-url "$remote" 2>/dev/null || true)"
      sanitized="$(python3 - "$url" <<'PY'
import sys
from urllib.parse import urlsplit, urlunsplit

value = sys.argv[1]
try:
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or "@" not in parsed.netloc:
        print(value)
    else:
        host = parsed.hostname or ""
        if parsed.port:
            host += f":{parsed.port}"
        print(urlunsplit((parsed.scheme, host, parsed.path, parsed.query, parsed.fragment)))
except ValueError:
    print(value)
PY
)"
      if [[ "$sanitized" != "$url" ]]; then
        git -C "$repo" remote set-url "$remote" "$sanitized"
      fi
    done < <(git -C "$repo" remote 2>/dev/null || true)
  done < <(find "$workspace" -type f -path '*/.git/config' -print0 2>/dev/null)
}

# True when something on the host is already listening on the port. Sandboxes
# default to host networking, so their listeners compete with everything else
# on the machine -- e.g. Forgejo's ssh listener sits on 2222, the old scheme's
# base ssh port, and an sshd that can't bind kills the whole sandbox at boot.
port_in_use() {
  local port="$1"
  if command -v ss >/dev/null 2>&1; then
    [[ -n "$(ss -tlnH "sport = :$port" 2>/dev/null)" ]]
    return
  fi
  (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null || return 1
  exec 3>&- 3<&- 2>/dev/null || true
  return 0
}

# Ports recorded by every known instance, one per line. Stopped instances
# aren't listening, so a pure port_in_use probe would hand their ports out
# again and the two containers would then collide when both run.
instance_recorded_ports() {
  "$ROOT_DIR/scripts/instance-state" ports "$ROOT_DIR/instances"
}

next_free_port() {
  local port="$1"
  local recorded="$2"

  while grep -qx "$port" <<<"$recorded" || port_in_use "$port"; do
    port=$((port + 1))
  done
  printf '%s\n' "$port"
}

allocate_default_ports() {
  local recorded

  recorded="$(instance_recorded_ports)"
  printf '%s %s %s\n' \
    "$(next_free_port 6080 "$recorded")" \
    "$(next_free_port 5900 "$recorded")" \
    "$(next_free_port 2222 "$recorded")"
}

ensure_instance_env() {
  local instance_name="${1:-default}"
  local env_path
  local web_port
  local vnc_port
  local ssh_port

  ensure_instance_layout "$instance_name"
  env_path="$(instance_env_path "$instance_name")"
  "$ROOT_DIR/scripts/instance-state" migrate \
    "$env_path" "$(instance_meta_dir "$instance_name")/instance.env"
  if [[ -f "$env_path" ]]; then
    return
  fi

  read -r web_port vnc_port ssh_port < <(allocate_default_ports)
  "$ROOT_DIR/scripts/instance-state" init \
    "$env_path" "$instance_name" "$web_port" "$vnc_port" "$ssh_port"
}

load_instance_env() {
  local instance_name="${1:-default}"
  local env_path

  ensure_instance_env "$instance_name"
  env_path="$(instance_env_path "$instance_name")"
  while IFS= read -r -d '' key && IFS= read -r -d '' value; do
    printf -v "$key" '%s' "$value"
  done < <("$ROOT_DIR/scripts/instance-state" export "$env_path")
  SANDBOX_AUDIO="${SANDBOX_AUDIO:-${AUDIO:-0}}"
  SANDBOX_BLUETOOTH="${SANDBOX_BLUETOOTH:-${BLUETOOTH:-0}}"
  SANDBOX_WIFI="${SANDBOX_WIFI:-${WIFI:-0}}"
  SANDBOX_BATTERY="${SANDBOX_BATTERY:-${BATTERY:-0}}"
  SANDBOX_WINE="${SANDBOX_WINE:-${WINE:-0}}"
  SANDBOX_ANDROID="${SANDBOX_ANDROID:-${ANDROID:-0}}"
  SANDBOX_IOS="${SANDBOX_IOS:-${IOS:-0}}"
  SANDBOX_HOST_DISPLAY="${SANDBOX_HOST_DISPLAY:-${HOST_DISPLAY:-0}}"
  SANDBOX_CLIPBOARD="${SANDBOX_CLIPBOARD:-${CLIPBOARD:-0}}"
}

# Translate an instance's SHM_SIZE setting into a concrete value for podman's
# --shm-size. "auto" mirrors the kernel's own default for /dev/shm on a real
# machine (half of physical RAM), so browsers never hit an artificial ceiling
# that would not exist outside the sandbox. tmpfs pages are allocated lazily,
# so the unused headroom costs no memory.
resolve_shm_size() {
  local configured="${1:-auto}"
  local half_ram

  if [[ "$configured" != auto ]]; then
    printf '%s\n' "$configured"
    return
  fi
  half_ram="$(awk '/^MemTotal:/ {printf "%dk", $2 / 2}' /proc/meminfo 2>/dev/null || true)"
  printf '%s\n' "${half_ram:-1g}"
}

save_instance_env() {
  local instance_name="${1:-default}"
  local env_path
  env_path="$(instance_env_path "$instance_name")"
  "$ROOT_DIR/scripts/instance-state" write "$env_path" \
    "INSTANCE_NAME=$INSTANCE_NAME" \
    "CONTAINER_NAME=$CONTAINER_NAME" \
    "WEB_PORT=$WEB_PORT" \
    "VNC_PORT=$VNC_PORT" \
    "SSH_PORT=$SSH_PORT" \
    "DISPLAY_SIZE=$DISPLAY_SIZE" \
    "PROFILE=$PROFILE" \
    "SHM_SIZE=$SHM_SIZE" \
    "AUDIO=${SANDBOX_AUDIO:-0}" \
    "BLUETOOTH=${SANDBOX_BLUETOOTH:-0}" \
    "WIFI=${SANDBOX_WIFI:-0}" \
    "BATTERY=${SANDBOX_BATTERY:-0}" \
    "WINE=${SANDBOX_WINE:-0}" \
    "ANDROID=${SANDBOX_ANDROID:-0}" \
    "IOS=${SANDBOX_IOS:-0}" \
    "HOST_DISPLAY=${SANDBOX_HOST_DISPLAY:-0}" \
    "CLIPBOARD=${SANDBOX_CLIPBOARD:-0}"
}

ensure_instance_keys() {
  local instance_name="${1:-default}"
  local ssh_dir
  local client_key
  local host_key

  ensure_instance_layout "$instance_name"
  ssh_dir="$(instance_dir "$instance_name")/ssh"
  client_key="$ssh_dir/client_ed25519"
  host_key="$ssh_dir/host_ed25519_key"

  if [[ ! -f "$client_key" ]]; then
    generate_ssh_keypair "$client_key"
  fi
  if [[ ! -f "$host_key" ]]; then
    generate_ssh_keypair "$host_key"
  fi
  chmod 600 "$client_key" "$host_key"
  chmod 644 "$client_key.pub" "$host_key.pub"
}

prepare_instance_vnc_config() {
  local instance_name="${1:-default}"
  local config_path
  config_path="$(instance_meta_dir "$instance_name")/wayvnc.conf"
  # Do not pass a host credential into a server controlled by container root.
  # WayVNC is not published; host sudo gates the only SSH forwarding path.
  cat > "$config_path.tmp" <<EOF
address=0.0.0.0
port=$VNC_PORT
enable_auth=false
EOF
  chmod 600 "$config_path.tmp"
  mv -f "$config_path.tmp" "$config_path"
}

generate_ssh_keypair() {
  local target="$1"

  if command -v ssh-keygen >/dev/null 2>&1; then
    ssh-keygen -q -t ed25519 -N '' -f "$target" >/dev/null
    return
  fi

  python - "$target" <<'PY'
from pathlib import Path
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

target = Path(sys.argv[1])
key = ed25519.Ed25519PrivateKey.generate()
private_key = key.private_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PrivateFormat.OpenSSH,
    encryption_algorithm=serialization.NoEncryption(),
)
public_key = key.public_key().public_bytes(
    encoding=serialization.Encoding.OpenSSH,
    format=serialization.PublicFormat.OpenSSH,
)
target.write_bytes(private_key)
target.with_suffix(target.suffix + ".pub").write_bytes(public_key + b"\n")
PY
}
