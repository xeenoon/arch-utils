#!/usr/bin/env bash
# Provision a sandbox/agent bot account + scoped token in Forgejo.
# This is the ONLY extra step to onboard an agent: the sandbox is then handed
# the token + a repo name and follows the clone -> wip branch -> PR flow below.
#
#   FORGE_ADMIN_TOKEN=xxxx ./new-agent.sh <agent-name> [email]
#
set -euo pipefail

FORGE="${FORGE:-http://localhost:3000}"
ADMIN_TOKEN="${FORGE_ADMIN_TOKEN:?set FORGE_ADMIN_TOKEN}"
NAME="${1:?usage: new-agent.sh <agent-name> [email]}"
EMAIL="${2:-$NAME@bots.localhost}"
PASS="$(openssl rand -hex 24)"

api() { curl -sf -H "Authorization: token $ADMIN_TOKEN" "$@"; }

# 1. Create the bot user (admin API).
api -X POST "$FORGE/api/v1/admin/users" -H 'Content-Type: application/json' \
  -d "{\"username\":\"$NAME\",\"email\":\"$EMAIL\",\"password\":\"$PASS\",\"must_change_password\":false}" \
  >/dev/null && echo "created bot user: $NAME"

# 2. Mint a token scoped to just what an agent needs (read/write repos + PRs).
TOKEN="$(api -X POST "$FORGE/api/v1/admin/users/$NAME/tokens" -H 'Content-Type: application/json' \
  -d '{"name":"sandbox","scopes":["write:repository","write:issue"]}' \
  | sed -n 's/.*"sha1":"\([^"]*\)".*/\1/p')"

cat <<EOF

Agent '$NAME' provisioned.
  token: $TOKEN   (store in the sandbox's secret store; not printed again)

Sandbox flow (hand it REPO + token):
  git clone http://$NAME:\$TOKEN@localhost:3000/xeenoon/\$REPO.git
  cd \$REPO && git checkout -b wip/\$TASK
  # ...edit, commit...
  git push origin wip/\$TASK
  curl -X POST http://localhost:3000/api/v1/repos/xeenoon/\$REPO/pulls \\
    -H "Authorization: token \$TOKEN" -H 'Content-Type: application/json' \\
    -d '{"head":"wip/'\$TASK'","base":"main","title":"'\$TASK'"}'
EOF
