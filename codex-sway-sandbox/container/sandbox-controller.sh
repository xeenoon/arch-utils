#!/usr/bin/env bash
set -euo pipefail

# OpenSSH carries TERM with a requested PTY but does not forward COLORTERM by
# default. Keep truecolor detection consistent with the host's Foot terminal.
export COLORTERM="${COLORTERM:-truecolor}"

if [[ $# -gt 0 && "$1" == "--" ]]; then
  shift
fi

# sshd starts command sessions with a sanitized environment, so image-level
# Android variables do not reach the helper even though they are present in
# `podman exec`. Restore them here for both interactive and remote sessions.
if [[ -x /opt/android-sdk/platform-tools/adb ]]; then
  export ANDROID_HOME="${ANDROID_HOME:-/opt/android-sdk}"
  export ANDROID_SDK_ROOT="${ANDROID_SDK_ROOT:-$ANDROID_HOME}"
  export JAVA_HOME="${JAVA_HOME:-/usr/lib/jvm/java-17-openjdk}"
  export PATH="/usr/local/bin:$ANDROID_SDK_ROOT/cmdline-tools/latest/bin:$ANDROID_SDK_ROOT/platform-tools:$ANDROID_SDK_ROOT/emulator:$ANDROID_SDK_ROOT/build-tools/36.0.0:$PATH"
fi

if [[ $# -gt 0 ]]; then
  exec bash -c "$*"
fi

exec bash --rcfile /etc/sandbox/close-bashrc.sh -i
