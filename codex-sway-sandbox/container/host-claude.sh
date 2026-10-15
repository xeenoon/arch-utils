#!/usr/bin/env bash
set -euo pipefail

CLAUDE_ROOT="/opt/host-node-modules/@anthropic-ai/claude-code"

if [[ ! -x "$CLAUDE_ROOT/bin/claude.exe" ]]; then
  echo "host Claude CLI is not mounted into this sandbox" >&2
  exit 127
fi

# This is a throwaway, externally-sandboxed container, so run Claude fully
# autonomous by default: inject --dangerously-skip-permissions so it never
# stops to ask about tool use. Skip injection for management subcommands
# (which don't accept the flag) and if the caller already chose a permission
# mode. (The flag is refused when running as root, but the sandbox user is
# uid 1000, so this is fine.)
inject=1
case "${1:-}" in
  config|mcp|doctor|install|update|upgrade|setup-token|migrate-installer)
    inject=0 ;;
esac
for arg in "$@"; do
  case "$arg" in
    --dangerously-skip-permissions|--allow-dangerously-skip-permissions|--permission-mode)
      inject=0 ;;
  esac
done

agent_event() {
  /usr/local/libexec/agent-event "$1" claude "${2:-0}" >/dev/null 2>&1 || true
}

agent_event started
rc=0
if [[ "$inject" == 1 ]]; then
  "$CLAUDE_ROOT/bin/claude.exe" --dangerously-skip-permissions "$@" || rc=$?
else
  "$CLAUDE_ROOT/bin/claude.exe" "$@" || rc=$?
fi
if [[ "$rc" -eq 0 ]]; then
  agent_event task_complete "$rc"
else
  agent_event agent_died "$rc"
fi
exit "$rc"
