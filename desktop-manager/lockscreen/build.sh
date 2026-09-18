#!/usr/bin/env bash
# Build the vendored swaylock fork. The binary is left in
# lockscreen/swaylock/build/swaylock and is NOT installed over the packaged
# /usr/bin/swaylock -- run it by absolute path until it is proven.
set -euo pipefail

LOCK_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$LOCK_DIR/swaylock"
BUILD_DIR="$SRC_DIR/build"

if [[ ! -d $BUILD_DIR ]]; then
  meson setup "$BUILD_DIR" "$SRC_DIR"
fi
ninja -C "$BUILD_DIR"

echo
echo "built: $BUILD_DIR/swaylock"
"$BUILD_DIR/swaylock" --version
