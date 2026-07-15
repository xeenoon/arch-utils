#!/usr/bin/env bash
set -euo pipefail

SESSION=controller
STATUS_FILE=/tmp/sandbox-controller.status

if [[ $# -gt 0 && "$1" == "--" ]]; then
  shift
fi

if [[ $# -gt 0 ]]; then
  command="$*"
else
  command="bash --rcfile /etc/sandbox/close-bashrc.sh -i"
fi

if ! tmux has-session -t "$SESSION" 2>/dev/null; then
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
  tmux new-session -d -s "$SESSION" "$runner"
fi

set +e
tmux attach-session -t "$SESSION"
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

exit "$tmux_rc"
