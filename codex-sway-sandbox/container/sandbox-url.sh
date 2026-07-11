#!/usr/bin/env bash
set -euo pipefail

# Prints the host-side URLs for viewing this sandbox, using the same ports the
# host launcher (scripts/start) publishes/binds. Works from any shell inside
# the container -- ssh sessions get these via ~/.ssh/environment (see
# prepare_ssh_access in entrypoint.sh), the entrypoint's own children get them
# directly from its environment.
web_port="${SANDBOX_WEB_LISTEN_PORT:-6080}"
vnc_port="${SANDBOX_VNC_LISTEN_PORT:-5900}"
ssh_port="${SANDBOX_SSH_LISTEN_PORT:-2222}"

cat <<EOF
browser=http://127.0.0.1:${web_port}/vnc.html?autoconnect=true&resize=scale
vnc=127.0.0.1:${vnc_port}
ssh=sandbox@127.0.0.1:${ssh_port}
EOF
