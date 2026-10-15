#!/usr/bin/env python3
"""Resolve `$mod+N` inside whichever desktop you are currently on.

Bound to `$mod+1..0` and `$mod+Shift+1..0` in place of sway's own
`workspace number N`. Each desktop owns a band of sway's numbering (see
desktops.py), so "workspace 3" means local slot 3 of the current band:
desktop 1's 3 is sway 3, desktop 2's 3 is sway 13.

Which desktop you are on is read from the focused workspace rather than
from stored state, so this cannot drift out of step with reality — if you
are on sway workspace 14, you are on desktop 2, and that is that.

Kept deliberately small: it runs on every workspace keypress, so it does
one IPC read, one IPC write, and imports nothing heavy.
"""

from __future__ import annotations

import json
import subprocess
import sys

from desktops import desktop_of, sway_num

USAGE = "usage: desktop_workspace.py {switch|move|desktop} <n>"


def focused_num() -> int:
    """The focused workspace's sway number, or 1 if sway cannot say."""
    try:
        result = subprocess.run(["swaymsg", "-t", "get_workspaces", "-r"],
                                capture_output=True, text=True, check=False,
                                timeout=2)
        workspaces = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 1
    if not isinstance(workspaces, list):
        return 1
    for entry in workspaces:
        if isinstance(entry, dict) and entry.get("focused"):
            num = entry.get("num")
            return num if isinstance(num, int) and num >= 1 else 1
    return 1


def run(*command: str) -> int:
    try:
        subprocess.run(["swaymsg", *command], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=False, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return 1
    return 0


def main(argv) -> int:
    if len(argv) != 2:
        print(USAGE, file=sys.stderr)
        return 2
    action, raw = argv
    try:
        n = int(raw)
    except ValueError:
        print(USAGE, file=sys.stderr)
        return 2

    if action == "desktop":
        # Jump to another desktop, landing on its local slot 1.
        return run("workspace", "number", str(sway_num(n, 1)))

    target = sway_num(desktop_of(focused_num()), n)
    if action == "switch":
        return run("workspace", "number", str(target))
    if action == "move":
        return run("move", "container", "to", "workspace", "number", str(target))
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
