#!/usr/bin/env bash
# Create each personal repo in Forgejo and push the local working copy.
# Idempotent: existing repos are skipped for creation but re-pushed.
#
#   FORGE_TOKEN=xxxx ./import-repos.sh
#
set -euo pipefail

FORGE="${FORGE:-http://localhost:3000}"
OWNER="${OWNER:-xeenoon}"
REPOS_DIR="${REPOS_DIR:-$HOME/repos}"
TOKEN="${FORGE_TOKEN:?set FORGE_TOKEN (see .secrets after install)}"

api() { curl -sf -H "Authorization: token $TOKEN" "$@"; }

for d in "$REPOS_DIR"/*/; do
  name="$(basename "$d")"
  # Skip the vendor tree (upstream clones) and the server repo is fine to host.
  [ "$name" = "vendor" ] && continue
  [ -d "$d/.git" ] || continue

  # Create the repo if it doesn't already exist.
  if api "$FORGE/api/v1/repos/$OWNER/$name" >/dev/null 2>&1; then
    echo "= $name (already on forge)"
  else
    api -X POST "$FORGE/api/v1/user/repos" \
      -H 'Content-Type: application/json' \
      -d "{\"name\":\"$name\",\"private\":true,\"default_branch\":\"main\"}" >/dev/null
    echo "+ $name (created)"
  fi

  # Point origin at the clean URL for day-to-day use...
  git -C "$d" remote remove origin 2>/dev/null || true
  git -C "$d" remote add origin "$FORGE/$OWNER/$name.git"
  # ...but push with an ephemeral credentialed URL so no token lands in .git/config.
  push_url="http://${OWNER}:${TOKEN}@${FORGE#http://}/$OWNER/$name.git"
  git -C "$d" push "$push_url" 'refs/heads/*:refs/heads/*' --force
  git -C "$d" push "$push_url" 'refs/tags/*:refs/tags/*' 2>/dev/null || true
  git -C "$d" config branch.main.remote origin
  git -C "$d" config branch.main.merge refs/heads/main
  echo "  pushed $name"
done
echo "Done. Browse: $FORGE/$OWNER"
