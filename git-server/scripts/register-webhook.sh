#!/usr/bin/env bash
# Register (or update) the push-to-main webhook on a repo, pointing at the
# listener installed by install-webhook.sh.
#
#   scripts/register-webhook.sh <repo> [<repo> ...]
#
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SECRETS="$REPO_DIR/.secrets"
FORGE="${FORGE:-http://localhost:3000}"
OWNER="${OWNER:-xeenoon}"
# Forgejo runs with host networking (see quadlet/forgejo.container), so it
# shares the host's network namespace and reaches the listener via localhost.
WEBHOOK_URL="${WEBHOOK_URL:-http://localhost:9001/webhook}"

[[ $# -ge 1 ]] || { echo "usage: $0 <repo> [<repo> ...]" >&2; exit 1; }
[[ -f "$SECRETS" ]] || { echo "missing $SECRETS (run scripts/install.sh first)" >&2; exit 1; }
# shellcheck disable=SC1090
source "$SECRETS"
: "${FORGE_TOKEN:?FORGE_TOKEN missing from $SECRETS}"
: "${WEBHOOK_SECRET:?WEBHOOK_SECRET missing from $SECRETS -- run scripts/install-webhook.sh first}"

api() { curl -sf -H "Authorization: token $FORGE_TOKEN" "$@"; }

for repo in "$@"; do
  existing="$(api "$FORGE/api/v1/repos/$OWNER/$repo/hooks")"
  hook_id="$(printf '%s' "$existing" | python3 -c "
import json, sys
for h in json.load(sys.stdin):
    if h.get('config', {}).get('url') == '$WEBHOOK_URL':
        print(h['id']); break
")"

  payload="$(python3 -c "
import json
print(json.dumps({
    'type': 'gitea',
    'config': {'url': '$WEBHOOK_URL', 'content_type': 'json', 'secret': '$WEBHOOK_SECRET'},
    'events': ['push'],
    'branch_filter': 'main',
    'active': True,
}))
")"

  if [[ -n "$hook_id" ]]; then
    api -X PATCH "$FORGE/api/v1/repos/$OWNER/$repo/hooks/$hook_id" \
      -H 'Content-Type: application/json' -d "$payload" >/dev/null
    echo "= $repo (webhook updated)"
  else
    api -X POST "$FORGE/api/v1/repos/$OWNER/$repo/hooks" \
      -H 'Content-Type: application/json' -d "$payload" >/dev/null
    echo "+ $repo (webhook created)"
  fi
done
