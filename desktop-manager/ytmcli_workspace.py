#!/usr/bin/env python3
"""Launch ytmcli when its persistent Waybar workspace button is selected."""

import fcntl
import json
import os
import subprocess
import sys


WORKSPACE = "0:__ytmcli"
RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
LOCK_PATH = os.path.join(RUNTIME_DIR, "ytmcli-workspace-listener.lock")
FOCUS_SCRIPT = os.path.expanduser("~/.config/sway/scripts/focus-ytmcli.sh")


def activate_if_selected(event):
    current = event.get("current") or {}
    if current.get("name") != WORKSPACE or not current.get("focused"):
        return
    subprocess.Popen(
        [FOCUS_SCRIPT],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def main():
    lock = open(LOCK_PATH, "w", encoding="utf-8")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return 0

    listener = subprocess.Popen(
        ["swaymsg", "-m", "-t", "subscribe", "-r", '["workspace"]'],
        stdout=subprocess.PIPE,
        text=True,
    )
    if listener.stdout is None:
        return 1
    for line in listener.stdout:
        try:
            activate_if_selected(json.loads(line))
        except ValueError:
            continue
    return listener.wait()


if __name__ == "__main__":
    sys.exit(main())
