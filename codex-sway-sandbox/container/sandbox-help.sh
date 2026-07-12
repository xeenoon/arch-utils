#!/usr/bin/env bash
set -euo pipefail

# Installed as /usr/local/bin/sandbox inside the container image (a different
# PATH/namespace than the host-side ./sandbox launcher, so no collision).
# `sandbox --help` gives an in-sandbox directory of the tooling available
# here, since none of it is discoverable via a single --help otherwise.

case "${1:-}" in
  -h|--help|"") ;;
  *)
    echo "sandbox: unknown option '$1'" >&2
    echo "usage: sandbox --help" >&2
    exit 1
    ;;
esac

cat <<'EOF'
Commands available inside this sandbox:

  sandbox --help       show this list
  sandbox-url          print this instance's browser=/vnc=/ssh= URLs
  wlpointer --help      inject cursor movement, clicks, and scroll (headless seat)
  wtype                 inject keyboard input
  claude                run the host-mounted Claude Code CLI
  codex                 run the host-mounted Codex CLI
EOF

if command -v wine >/dev/null 2>&1; then
  cat <<'EOF'
  wine                   run Windows GUI/console apps (this sandbox was booted with --wine)
EOF
fi

if [[ -d /workspace/.agent/bin ]]; then
  cat <<'EOF'

Agent workflow (this sandbox was opened on a repo):
  new-task <desc>            sync main, branch wip/<desc>
  open-pr <branch> <title>   open a PR against main (body on stdin)
  close                      kill this sandbox and remove the instance
EOF
fi
