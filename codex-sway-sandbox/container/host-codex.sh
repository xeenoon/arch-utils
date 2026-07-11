#!/usr/bin/env bash
set -euo pipefail

CODEX_ROOT="/opt/host-node-modules/@openai/codex"

if [[ ! -f "$CODEX_ROOT/bin/codex.js" ]]; then
  echo "host Codex CLI is not mounted into this sandbox" >&2
  exit 127
fi

# Throwaway, externally-sandboxed container: run Codex fully autonomous by
# default. Codex's own approval prompts and sandbox are redundant in here, so
# inject --dangerously-bypass-approvals-and-sandbox for normal runs (TUI and
# `exec`). Skip it for management subcommands and if the caller already picked
# an approval/sandbox policy.
inject=1
case "${1:-}" in
  login|logout|mcp|completion|app-server|sandbox|debug)
    inject=0 ;;
esac
for arg in "$@"; do
  case "$arg" in
    --dangerously-bypass-approvals-and-sandbox|--full-auto|-a|--ask-for-approval|-s|--sandbox)
      inject=0 ;;
  esac
done

if [[ "$inject" == 1 ]]; then
  exec node "$CODEX_ROOT/bin/codex.js" --dangerously-bypass-approvals-and-sandbox "$@"
fi

exec node "$CODEX_ROOT/bin/codex.js" "$@"
