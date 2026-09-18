#!/usr/bin/env bash
# Install the patched swaylock as the session's lock screen.
#
# It goes to ~/.local/bin/swaylock, which comes first on PATH and so shadows
# the packaged /usr/bin/swaylock for `swaylock` invocations -- the $mod+l
# binding, swayidle's before-sleep, and desktop-manager's own calls. No sudo,
# and the packaged binary is left untouched as a fallback.
#
# This copies rather than symlinks the build output on purpose: a `ninja clean`
# or a failed rebuild must not be able to break the lock screen.
#
# To revert:   rm ~/.local/bin/swaylock
set -euo pipefail

LOCK_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="$HOME/.local/bin"
TARGET="$TARGET_DIR/swaylock"

"$LOCK_DIR/build.sh" >/dev/null
BUILT="$LOCK_DIR/swaylock/build/swaylock"

# Refuse to install something that cannot even report its own version.
"$BUILT" --version >/dev/null

mkdir -p "$TARGET_DIR"
install -m 755 "$BUILT" "$TARGET"

echo "installed: $TARGET"
echo "resolves to: $(command -v swaylock)"
"$TARGET" --version
