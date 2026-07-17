#!/usr/bin/env bash
set -euo pipefail

SESSION=controller
STATUS_FILE=/tmp/sandbox-controller.status
RESURRECT_DIR="${HOME:-/home/sandbox}/.tmux/resurrect"
TMUX_RESURRECT_PLUGIN_DIR="${TMUX_RESURRECT_DIR:-/opt/desktop-manager/vendor/tmux-resurrect}"
RESURRECT_SAVE="$TMUX_RESURRECT_PLUGIN_DIR/scripts/save.sh"
RESURRECT_RESTORE="$TMUX_RESURRECT_PLUGIN_DIR/scripts/restore.sh"

if [[ $# -gt 0 && "$1" == "--" ]]; then
  shift
fi

if [[ $# -gt 0 ]]; then
  command="$*"
else
  command="bash --rcfile /etc/sandbox/close-bashrc.sh -i"
fi

write_fresh_runner() {
  rm -f "$STATUS_FILE"
  runner="$(mktemp /tmp/sandbox-controller.XXXXXX)"
  command_file="$(mktemp /tmp/sandbox-controller-command.XXXXXX)"
  printf '%s\n' "$command" > "$command_file"
  cat > "$runner" <<EOF
#!/usr/bin/env bash
set +e
bash "$command_file"
rc=\$?
printf '%s\n' "\$rc" > "$STATUS_FILE"
rm -f "$runner"
rm -f "$command_file"
exit "\$rc"
EOF
  chmod +x "$runner"
  tmux -u new-session -d -s "$SESSION" "$runner"
}

resurrect_available() {
  [[ -x "$RESURRECT_RESTORE" ]] || return 1
  [[ -e "$RESURRECT_DIR/last" ]] || return 1
}

tmux_context_env() {
  local socket_path pane_id

  socket_path="$(tmux display-message -p -t "$SESSION:" '#{socket_path}' 2>/dev/null || true)"
  pane_id="$(tmux display-message -p -t "$SESSION:" '#{pane_id}' 2>/dev/null || true)"
  pane_id="${pane_id#%}"
  [[ -n "$socket_path" && "$pane_id" =~ ^[0-9]+$ ]] || return 1
  printf '%s,%s,%s\n' "$socket_path" "$$" "$pane_id"
}

run_resurrect_restore() {
  local tmux_env

  tmux_env="$(tmux_context_env)" || return 1
  TMUX="$tmux_env" "$RESURRECT_RESTORE" >/tmp/sandbox-logs/tmux-resurrect-restore.log 2>&1
}

run_resurrect_save() {
  local tmux_env

  [[ -x "$RESURRECT_SAVE" ]] || return 1
  tmux_env="$(tmux_context_env)" || return 1
  TMUX="$tmux_env" "$RESURRECT_SAVE" quiet >/tmp/sandbox-logs/tmux-resurrect-save.log 2>&1
}

if ! tmux has-session -t "$SESSION" 2>/dev/null; then
  write_fresh_runner
  if resurrect_available; then
    run_resurrect_restore || true
  fi
fi

set +e
# The SSH server deliberately does not accept client locale variables. Force
# UTF-8 for each attachment; otherwise tmux renders non-ASCII characters as
# underscores when the connecting client's locale is missing or non-UTF-8.
tmux -u attach-session -t "$SESSION"
tmux_rc=$?
set -e

for _ in {1..20}; do
  tmux has-session -t "$SESSION" 2>/dev/null || break
  sleep 0.05
done

if ! tmux has-session -t "$SESSION" 2>/dev/null && [[ -f "$STATUS_FILE" ]]; then
  read -r controller_rc < "$STATUS_FILE" || controller_rc=0
  rm -f "$STATUS_FILE"
  exit "$controller_rc"
fi

if tmux has-session -t "$SESSION" >/dev/null 2>&1; then
  run_resurrect_save || true
fi

exit "$tmux_rc"
