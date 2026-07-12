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

# The view stack can be intentionally off: a native monitor attach
# (./sandbox attach on the host) stops sandbox-view until detach. Only warn
# when the pid dir exists (i.e. this image has sandbox-view at all).
if [[ -d /tmp/sandbox-view ]] \
  && ! { [[ -f /tmp/sandbox-view/novnc.pid ]] \
         && kill -0 "$(cat /tmp/sandbox-view/novnc.pid)" 2>/dev/null; }; then
  echo "note: browser/vnc view is OFF while attached to a host monitor ('sandbox detach' turns it back on)"
fi
