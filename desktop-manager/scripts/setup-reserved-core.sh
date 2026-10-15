#!/usr/bin/env bash
# Apply the root-side half of the reserved-core setup.
#
# build.sh installs everything that lives under the user's own systemd
# manager. These two steps need root and so are kept out of it:
#
#   1. Delegate the cpuset controller to the user manager. Arch delegates
#      "cpu memory pids" by default, so without this systemd parses every
#      AllowedCPUs= setting and then silently ignores it.
#   2. Provision disk swap, so memory pressure has somewhere to spill
#      instead of going straight to a global OOM.
#
# Run from anywhere -- the repo is located from this script's own path.
# Re-running is safe.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"

DROPIN_SOURCE="$REPO_DIR/config/systemd/system/user@.service.d/10-delegate-cpuset.conf"
DROPIN_TARGET="/etc/systemd/system/user@.service.d/10-delegate-cpuset.conf"
SWAP_SCRIPT="$SCRIPT_DIR/setup-swap.sh"

RUN_SWAP=1
RESTART_USER_MANAGER=0

usage() {
  cat <<'USAGE'
usage: setup-reserved-core.sh [options]

  --no-swap           Only delegate cpuset; skip swapfile provisioning.
  --restart-manager   Restart user@<uid>.service so cpuset delegation takes
                      effect now. This kills your background user services
                      (podman containers, forgejo, the sandbox cockpit) but
                      NOT sway -- the compositor runs in a login session
                      scope, outside the user manager. Without this flag the
                      delegation applies at your next login.
  -h, --help          Show this message.
USAGE
}

while (($#)); do
  case "$1" in
    --no-swap) RUN_SWAP=0 ;;
    --restart-manager) RESTART_USER_MANAGER=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

# Work out whose user manager we are configuring before re-exec'ing as
# root, since $SUDO_UID is the only trace of the caller afterwards.
TARGET_UID="${SUDO_UID:-$(id -u)}"
TARGET_USER="$(id -un "$TARGET_UID")"

if [[ $EUID -ne 0 ]]; then
  echo "==> Re-running as root via sudo"
  exec sudo -- "$0" "$@"
fi

if [[ "$TARGET_UID" == "0" ]]; then
  echo "refusing to configure root's user manager; run this as your own user" >&2
  exit 1
fi

log() { printf '==> %s\n' "$*"; }

if [[ ! -f "$DROPIN_SOURCE" ]]; then
  echo "missing $DROPIN_SOURCE" >&2
  echo "(is $REPO_DIR the desktop-manager checkout?)" >&2
  exit 1
fi

log "Delegating the cpuset controller to user managers"
install -Dm644 "$DROPIN_SOURCE" "$DROPIN_TARGET"
systemctl daemon-reload
echo "    installed $DROPIN_TARGET"

if ((RUN_SWAP)); then
  if [[ -x "$SWAP_SCRIPT" ]]; then
    log "Provisioning swap"
    "$SWAP_SCRIPT"
  else
    echo "warning: $SWAP_SCRIPT not found or not executable; skipping swap" >&2
  fi
fi

# The check has to look *inside* the user manager, not at the slice
# containing it. The system manager enables cpuset on user-<uid>.slice for
# its own children, so that file gains "cpuset" as soon as the drop-in is
# read -- while the running systemd --user, started under the old
# delegation, still cannot apply AllowedCPUs to the slices underneath it.
# user@<uid>.service/cgroup.subtree_control is the one that answers
# "can term.slice actually be confined?".
SUBTREE="/sys/fs/cgroup/user.slice/user-${TARGET_UID}.slice/user@${TARGET_UID}.service/cgroup.subtree_control"
delegated() { grep -qw cpuset "$SUBTREE" 2>/dev/null; }

if ((RESTART_USER_MANAGER)) && ! delegated; then
  log "Restarting user@${TARGET_UID}.service so delegation takes effect"
  echo "    (sway survives this; background user services do not)"
  systemctl restart "user@${TARGET_UID}.service"
  # The manager needs a moment before its cgroup attributes settle.
  for _ in $(seq 1 40); do
    delegated && break
    sleep 0.25
  done
fi

echo
log "Result"
if delegated; then
  echo "    cpuset delegated: yes -- AllowedCPUs= is now enforced"
else
  echo "    cpuset delegated: NOT YET"
  echo "    The drop-in is installed but user@${TARGET_UID}.service is still"
  echo "    running with the old delegation. Log out and back in, or re-run"
  echo "    this script with --restart-manager."
fi

echo "    swap devices:"
swapon --show --noheadings | sed 's/^/      /' || echo "      (none)"

echo
echo "Verify the split with:  python3 $REPO_DIR/cpu_reserve.py show"
