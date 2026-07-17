#!/usr/bin/env bash
set -euo pipefail

# Regression for host images that error inside Codex when pasted through the
# clipboard-history popup (route: attached native window -> paste-attached) or
# over a plain SSH session. In both cases the guest-side Ctrl+V used to fire
# before the host payload had reached the sandbox clipboard, so Codex read a
# stale/empty clipboard. These assertions lock in the two fixes.

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

paste_attached="$repo_root/scripts/paste-attached"
ssh_script="$repo_root/scripts/ssh"

# 1. paste-attached must push the payload to the sandbox itself and confirm it
#    landed, rather than trusting a blind sleep + the 300ms bridge poll.
grep -Fq 'remote_hash' "$paste_attached" || {
  echo "FAIL: paste-attached no longer verifies the sandbox clipboard before pasting" >&2
  exit 1
}
grep -Fq 'wl-copy --type' "$paste_attached" || {
  echo "FAIL: paste-attached no longer copies the payload directly to the sandbox" >&2
  exit 1
}
grep -Eq '\[\[ "\$\(remote_hash "\$host_mime".*== "\$host_hash" \]\] && break' "$paste_attached" || {
  echo "FAIL: paste-attached does not wait for the sandbox clipboard to match the host payload" >&2
  exit 1
}

# The only remaining unconditional `sleep` must be the fallback for an
# unrecognized payload, not the primary path.
if grep -Eq '^sleep 0\.5' "$paste_attached"; then
  echo "FAIL: paste-attached still blindly sleeps on the primary paste path" >&2
  exit 1
fi

# 2. An interactive SSH session must bring up the bidirectional bridge so host
#    images reach the sandbox clipboard; a non-interactive remote command must
#    not silently enable sharing.
grep -Fq '"$SCRIPT_DIR/clipboard" share "$NAME"' "$ssh_script" || {
  echo "FAIL: interactive SSH does not enable host->sandbox clipboard sharing" >&2
  exit 1
}
grep -Fq 'if [[ -t 1 ]]; then' "$ssh_script" || {
  echo "FAIL: SSH clipboard sharing is not gated to interactive sessions" >&2
  exit 1
}

echo "PASS: popup/SSH image paste waits for the sandbox clipboard before injecting Ctrl+V"
