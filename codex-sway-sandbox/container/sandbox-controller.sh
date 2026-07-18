#!/usr/bin/env bash
set -euo pipefail

if [[ $# -gt 0 && "$1" == "--" ]]; then
  shift
fi

if [[ $# -gt 0 ]]; then
  exec bash -c "$*"
fi

exec bash --rcfile /etc/sandbox/close-bashrc.sh -i
