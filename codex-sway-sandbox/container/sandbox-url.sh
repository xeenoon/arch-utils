#!/usr/bin/env bash
set -euo pipefail

# Prints the host-side endpoints. Browser and raw VNC remain unreachable until
# the trusted host runs `./sandbox view <instance>` and passes sudo auth.
web_port="${SANDBOX_WEB_LISTEN_PORT:-6080}"
vnc_port="${SANDBOX_VNC_LISTEN_PORT:-5900}"
ssh_port="${SANDBOX_SSH_LISTEN_PORT:-2222}"

cat <<EOF
browser=http://127.0.0.1:${web_port}/vnc.html?autoconnect=true&resize=scale
vnc=127.0.0.1:${vnc_port}
ssh=sandbox@127.0.0.1:${ssh_port}
note=browser/vnc require an active host './sandbox view' session
EOF
