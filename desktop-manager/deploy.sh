#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
echo "deploy.sh is deprecated; running build.sh instead." >&2
exec "$SCRIPT_DIR/build.sh" "$@"
