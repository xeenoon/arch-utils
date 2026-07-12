[ -f "$HOME/.bashrc" ] && . "$HOME/.bashrc"

# `close`, defined for every interactive sandbox session (not just `sandbox
# <dir>` repo sessions). Exiting the shell with code 42 signals the host
# launcher to kill the container and remove the instance directory instead of
# just detaching. See scripts/ssh and the `sandbox` script's default case.
close() {
  local force=""
  [ "${1:-}" = "-f" ] && force=1
  if [ -z "$force" ] && [ -n "$(find /workspace -mindepth 1 -maxdepth 1 2>/dev/null)" ]; then
    echo "This sandbox's /workspace has files in it."
    read -r -p "Close and discard this sandbox anyway? [y/N] " ans
    case "$ans" in [Yy]*) ;; *) echo "close cancelled (use 'close -f' to force)"; return 1 ;; esac
  fi
  echo "closing sandbox..."
  exit 42
}

PS1='[sandbox \W]\$ '
echo "type 'close' to kill this sandbox and exit  ('exit' just detaches, leaves it running)"
