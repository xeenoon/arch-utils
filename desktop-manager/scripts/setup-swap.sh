#!/usr/bin/env bash
# Provision disk swap and tune reclaim so memory pressure degrades instead
# of killing the session.
#
# Before this script the machine's only swap is zram: 4G of *compressed
# pages held in RAM*. zram buys compression, not capacity -- it has no
# backing store, and the pages it holds are themselves resident. So when
# 14.9G filled up on 2026-09-14 there was physically nowhere to spill,
# and the kernel went straight to a global OOM that killed systemd --user,
# the session D-Bus, chromium and two nvim instances.
#
# A disk swapfile at a *lower* priority than zram gives the kernel that
# missing overflow: hot pages still compress into fast zram first, and
# only genuine overflow reaches the NVMe.
#
# Must run as root. Idempotent -- safe to re-run.
set -euo pipefail

SWAPFILE="${SWAPFILE:-/swapfile}"
SWAPSIZE="${SWAPSIZE:-16G}"
SWAPPRIO="${SWAPPRIO:-10}"      # below zram's 100, so zram is used first
SYSCTL_FILE="/etc/sysctl.d/90-desktop-memory.conf"

if [[ $EUID -ne 0 ]]; then
  echo "setup-swap.sh must run as root (try: sudo $0)" >&2
  exit 1
fi

log() { printf '==> %s\n' "$*"; }

if swapon --show=NAME --noheadings | grep -qx "$SWAPFILE"; then
  log "$SWAPFILE already active; leaving it alone"
else
  if [[ -e "$SWAPFILE" ]]; then
    log "$SWAPFILE exists but is not active; reusing it"
  else
    fstype="$(findmnt -no FSTYPE -T "$(dirname "$SWAPFILE")")"
    if [[ "$fstype" == "btrfs" ]]; then
      echo "refusing to create a swapfile on btrfs without NOCOW setup" >&2
      exit 1
    fi
    log "Allocating $SWAPSIZE at $SWAPFILE (fs: $fstype)"
    # fallocate can leave unwritten extents that swapon rejects; fall back
    # to a full write when mkswap later complains.
    if ! fallocate -l "$SWAPSIZE" "$SWAPFILE" 2>/dev/null; then
      log "fallocate unavailable; writing zeroes instead (slower)"
      dd if=/dev/zero of="$SWAPFILE" bs=1M count="$(( ${SWAPSIZE%G} * 1024 ))" status=progress
    fi
  fi

  chmod 600 "$SWAPFILE"
  chown root:root "$SWAPFILE"

  if ! mkswap "$SWAPFILE" >/dev/null 2>&1; then
    log "mkswap rejected the sparse file; rewriting it densely"
    rm -f "$SWAPFILE"
    dd if=/dev/zero of="$SWAPFILE" bs=1M count="$(( ${SWAPSIZE%G} * 1024 ))" status=progress
    chmod 600 "$SWAPFILE"
    mkswap "$SWAPFILE" >/dev/null
  fi

  log "Enabling $SWAPFILE at priority $SWAPPRIO"
  swapon --priority "$SWAPPRIO" "$SWAPFILE"
fi

if grep -qE "^[^#]*[[:space:]]swap[[:space:]]" /etc/fstab && grep -q "$SWAPFILE" /etc/fstab; then
  log "fstab entry already present"
else
  log "Adding $SWAPFILE to /etc/fstab"
  cp /etc/fstab "/etc/fstab.bak.$(date +%Y%m%d-%H%M%S)"
  printf '%s none swap defaults,pri=%s 0 0\n' "$SWAPFILE" "$SWAPPRIO" >> /etc/fstab
fi

log "Writing reclaim tuning to $SYSCTL_FILE"
cat > "$SYSCTL_FILE" <<'EOF'
# Swap eagerly: the primary swap device is zram (RAM-backed and fast), so
# the usual "swapping is slow" reasoning for a low value does not apply.
vm.swappiness = 100

# Start reclaiming further ahead of exhaustion. The default of 10 leaves
# so little headroom that a fast allocator (a render loading geometry,
# a container starting) can outrun kswapd and force a global OOM before
# reclaim catches up.
vm.watermark_scale_factor = 200

# Keep a floor of free memory the allocator cannot eat into, so the
# compositor can always allocate a frame.
vm.min_free_kbytes = 131072
EOF

sysctl --quiet -p "$SYSCTL_FILE"

log "Done. Current swap:"
swapon --show
