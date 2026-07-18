#!/usr/bin/env bash
# Gating wrapper around the ui flow. `ui run` exec steps are fire-and-forget
# (output and exit codes discarded), so check-pixels.py appends verdicts to
# proof/ios-triangle-pixels.log and this script fails unless every pixel
# assertion logged OK.
set -euo pipefail
cd "$(dirname "$0")/../.."
LOG=proof/ios-triangle-pixels.log

make -C examples/ios-triangle triangle
rm -f "$LOG"
ui run examples/ios-triangle/triangle-flow.json

# the last pixel check is async; give it a moment to finish logging
for _ in $(seq 20); do
    [ "$(grep -c '^OK' "$LOG" 2>/dev/null || true)" -ge 6 ] && break
    sleep 0.5
done

if grep '^FAIL' "$LOG"; then
    echo "ios-triangle test: FAIL (see $LOG)"
    exit 1
fi
ok=$(grep -c '^OK' "$LOG" || true)
if [ "$ok" -ne 6 ]; then
    echo "ios-triangle test: FAIL (expected 6 OK pixel checks, got $ok)"
    exit 1
fi
echo "ios-triangle test: PASS (all 6 pixel checks OK, flow completed)"
