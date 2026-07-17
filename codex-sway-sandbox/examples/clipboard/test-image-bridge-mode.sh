#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

start_count="$(grep -F '"$SCRIPT_DIR/clipboard" start "$NAME"' "$repo_root/scripts/start" | wc -l)"
[[ "$start_count" -eq 2 ]] || {
  echo "FAIL: expected both new and reused --clipboard startup paths to start the bridge" >&2
  exit 1
}

grep -Fq 'start_bridge share' "$repo_root/scripts/clipboard" || {
  echo "FAIL: explicit clipboard startup is not bidirectional" >&2
  exit 1
}

grep -Fq '"$SCRIPT_DIR/clipboard" export "$NAME"' "$repo_root/scripts/attach" || {
  echo "FAIL: detach no longer restores one-way clipboard export" >&2
  exit 1
}

echo "PASS: --clipboard starts bidirectional image transfer; detach restores export-only mode"
