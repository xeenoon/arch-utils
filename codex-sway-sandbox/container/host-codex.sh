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

agent_event() {
  /usr/local/libexec/agent-event "$1" codex "${2:-0}" >/dev/null 2>&1 || true
}

agent_event started
rc=0
if [[ "$inject" == 1 ]]; then
  node "$CODEX_ROOT/bin/codex.js" --dangerously-bypass-approvals-and-sandbox "$@" || rc=$?
else
  node "$CODEX_ROOT/bin/codex.js" "$@" || rc=$?
fi
if [[ "$rc" -eq 0 ]]; then
  agent_event task_complete "$rc"
else
  agent_event agent_died "$rc"
fi
exit "$rc"
