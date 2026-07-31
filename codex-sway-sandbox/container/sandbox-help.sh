#!/usr/bin/env bash
set -euo pipefail

# Installed as /usr/local/bin/sandbox inside the container image (a different
# PATH/namespace than the host-side ./sandbox launcher, so no collision).
# `sandbox --help` gives an in-sandbox directory of the tooling available
# here, since none of it is discoverable via a single --help otherwise.

case "${1:-}" in
  -h|--help|"") ;;
  detach)
    # The home dir is bind-mounted from the host, so this flag file is
    # visible to the host-side attach watcher, which closes the monitor viewer.
    mkdir -p "$HOME/.sandbox"
    : > "$HOME/.sandbox/detach-request"
    echo "detach requested: if this sandbox is on a host monitor, it will be released in a moment."
    echo "the sandbox keeps running."
    exit 0
    ;;
  session)
    case "${2:-}" in
      pause|close)
        mkdir -p "$HOME/.sandbox"
        request="$HOME/.sandbox/session-request"
        request_tmp="$request.$$"
        printf '%s\n' "$2" > "$request_tmp"
        mv -f "$request_tmp" "$request"
        echo "$2 session requested; the host will detach it first if needed."
        exit 0
        ;;
      *)
        echo "usage: sandbox session pause|close" >&2
        exit 1
        ;;
    esac
    ;;
  *)
    echo "sandbox: unknown option '$1'" >&2
    echo "usage: sandbox --help" >&2
    exit 1
    ;;
esac

cat <<'EOF'
Commands available inside this sandbox:

  sandbox --help       show this list
  sandbox detach       release the host monitor viewer (after host attach)
  sandbox session pause detach and pause this sandbox session
  sandbox session close detach and remove this sandbox session
  sandbox-url          print view endpoints (VNC requires host sudo unlock)
  close                 kill this sandbox and remove the instance
  ui --help             semantic desktop automation: inspect widgets by
                         role/label, click/type/drag/wait on them, and record
                         re-runnable flow test cases (ui run flow.json)
  wlpointer --help      inject cursor movement, clicks, drags, scroll (headless seat)
  wlkeyboard            inject key combos (ctrl+a, BackSpace, arrows) with a
                         full keymap; wtype only types plain text reliably
  wtype                 inject unicode text into the focused surface
  claude                run the host-mounted Claude Code CLI
  codex                 run the host-mounted Codex CLI
EOF

if command -v wine >/dev/null 2>&1; then
  cat <<'EOF'
  wine                   run Windows GUI/console apps (this sandbox was booted with --wine)
EOF
fi

if command -v android >/dev/null 2>&1; then
  cat <<'EOF'
  android --help          build/test apps and manage the headless API 36 AVD
EOF
fi

if command -v rcodesign >/dev/null 2>&1; then
  cat <<'EOF'
  iOS toolchain           $IOS_TOOLCHAIN_DIR contains the iPhoneOS SDK; rcodesign signs Mach-O binaries
EOF
fi

if [[ -d /workspace/.agent/bin ]]; then
  cat <<'EOF'

Agent workflow (this sandbox was opened on a repo):
  new-task <desc>            sync main, branch wip/<desc>
  open-pr <branch> <title>   open a PR against main (body on stdin)
EOF
fi
